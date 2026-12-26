"""Download orchestration with platform asset matching, mirror fallback,
SHA-256 verification and safe extraction.

The key UX promise: after "下载", the user always knows *where the file is*
and *how to use it*. A release asset is downloaded as-is; a repo without
releases is shallow-cloned into a folder and gets an auto-generated
使用说明.md.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

from . import db, paths
from .config import Config
from .github import GitHubClient, GitHubError

# asset classification -----------------------------------------------------
PLATFORM_PATTERNS = {
    "windows": re.compile(r"(windows|win64|win32|win-x64|win_amd64|\.exe$|\.msi$|pc-windows)", re.I),
    "macos": re.compile(r"(macos|mac_os|osx|darwin|\.dmg$|apple-darwin)", re.I),
    "linux": re.compile(r"(linux|ubuntu|\.deb$|\.rpm$|\.appimage|unknown-linux|linux-gnu|linux-musl)", re.I),
}
META_SUFFIX = (".sha256", ".sha512", ".sig", ".asc", ".md5", ".txt.json",
               ".json", ".sbom", ".spdx", ".spdx.json", ".provenance", ".txt", ".yml", ".yaml")
META_NAMES = {"latest.yml", "latest-mac.yml", "latest-linux.yml", "sha256sums", "checksums"}


def classify_asset(name: str) -> dict[str, Any]:
    lower = name.lower()
    plat = None
    for p, rx in PLATFORM_PATTERNS.items():
        if rx.search(lower):
            plat = p
            break
    # Check x64 BEFORE the 32-bit "x86/i386" branch because the triple
    # "x86_64" contains "x86" as a substring and used to be misclassified
    # as 32-bit — that is how ripgrep's i686 build got recommended.
    arch = None
    if re.search(r"(arm64|aarch64|apple-silicon)", lower):
        arch = "arm64"
    elif re.search(r"(x86[_-]64|x64|amd64)", lower):
        arch = "x64"
    elif re.search(r"(i[3-6]86|win32|x86(?!_64)|386)", lower):
        arch = "x86"
    if arch is None:
        arch = "x64"  # platform-agnostic archives are assumed usable on x64
    is_meta = lower.endswith(META_SUFFIX) or lower in META_NAMES or lower.endswith(".blockmap")
    # Side artifacts that are not installers even if their extension looks
    # like one (e.g. freefall.rb / *.pdb / *.dSYM.zip)
    if re.search(r"\.(pdb|deps|rlib|lib|dll)$", lower):
        is_meta = True
    if lower.endswith((".zip", ".tar.gz", ".tgz", ".7z", ".rar")):
        ext = "archive"
    elif lower.endswith(".exe"):
        ext = "exe"
    elif lower.endswith(".msi"):
        ext = "msi"
    elif lower.endswith((".dmg", ".pkg")):
        ext = "macos-installer"
    elif lower.endswith((".deb", ".rpm", ".appimage")):
        ext = "linux-pkg"
    elif lower.endswith(".apk"):
        ext = "apk"
    else:
        ext = Path(name).suffix.lstrip(".") or "bin"
    return {"platform": plat, "arch": arch, "kind": ext, "meta": is_meta}


def current_platform() -> tuple[str, str]:
    sysname = platform.system().lower()
    if sysname.startswith("win"):
        return "windows", ("arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x64")
    if sysname == "darwin":
        return "macos", ("arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x64")
    return "linux", ("arm64" if platform.machine().lower() in ("aarch64", "arm64") else "x64")


def pick_best_asset(assets: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Score assets for the current machine. Prefer exact platform, x64, installer."""
    plat, arch = current_platform()
    best = None
    best_score = -1e9
    for a in assets:
        if a.get("meta"):
            continue
        c = classify_asset(a["name"])
        s = 0.0
        if c["platform"] == plat:
            s += 10
        elif c["platform"] is None:
            s += 4  # platform-agnostic archive
        # Exact arch is strongly preferred; a 32-bit build on a 64-bit
        # machine still runs but we don't want it chosen when a native
        # build exists. (This is what flipped ripgrep to i686 before.)
        if c["arch"] == arch:
            s += 6
        elif c["arch"] == "x86" and arch == "x64":
            s += 0
        elif c["arch"] == "x64" and arch == "x64":
            s += 0
        s += {"exe": 4, "msi": 4, "archive": 2, "apk": 0}.get(c["kind"], 0)
        s -= a.get("size", 0) / 1e12  # ignore huge preference differences
        if s > best_score:
            best_score = s
            best = a
    return best


# download ------------------------------------------------------------------
class DownloadError(Exception):
    pass


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _try_fetch(url: str, dest: Path, progress: Any = None, cancel: threading.Event | None = None,
               timeout: int = 60) -> tuple[bool, str]:
    """Download url to dest with streaming; returns (ok, error)."""
    req = urllib.request.Request(url, headers={"User-Agent": "ToolRadar/0.1"})
    tmp = dest.with_suffix(dest.suffix + ".part")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            with tmp.open("wb") as f:
                while True:
                    if cancel and cancel.is_set():
                        raise DownloadError("已取消")
                    chunk = resp.read(1 << 16)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    if progress:
                        progress(done, total)
            if total and done != total:
                raise DownloadError(f"下载不完整 ({done}/{total})")
        os.replace(tmp, dest)
        return True, ""
    except Exception as e:  # noqa: BLE001
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        return False, f"{type(e).__name__}: {e}"


def download_asset(full_name: str, asset: dict[str, Any], cfg: Config,
                   dest_dir: Path | None = None, progress: Any = None,
                   cancel: threading.Event | None = None) -> dict[str, Any]:
    """Download one asset, trying mirrors.

    Returns a record that always includes `attempts`: one entry per URL that
    was tried, with its origin (direct / mirror), the URL and the failure
    reason. That is what makes "why did the download fail" answerable in the
    UI (issue #5) instead of a single opaque error.
    """
    base = dest_dir or Path(cfg.target_dir) / full_name.replace("/", "__")
    base.mkdir(parents=True, exist_ok=True)
    name = Path(asset["name"]).name  # never trust a path from API
    dest = base / name
    urls = [("direct", asset["browser_download_url"])]
    if cfg.data.get("mirror_enabled"):
        for prefix in cfg.data.get("mirror_prefixes") or []:
            urls.append((prefix.rstrip("/"), prefix.rstrip("/") + "/" + asset["browser_download_url"]))
    attempts: list[dict[str, Any]] = []
    last_err = ""
    for origin, u in urls:
        if progress:
            progress(-1, 0, u)
        ok, err = _try_fetch(u, dest, progress=progress, cancel=cancel)
        if ok:
            if dest.stat().st_size < 4096:
                try:
                    head = dest.read_bytes()[:512].lower()
                    if b"<html" in head or b"<!doctype" in head:
                        last_err = "服务器返回了 HTML 错误页"
                        dest.unlink(missing_ok=True)
                        attempts.append({"origin": origin, "url": u, "ok": False, "error": last_err})
                        continue
                except Exception:
                    pass
            sha = asset.get("sha256") or ""
            if sha and _sha256_file(dest).lower() != sha.lower():
                dest.unlink(missing_ok=True)
                last_err = "SHA-256 校验失败"
                attempts.append({"origin": origin, "url": u, "ok": False, "error": last_err})
                continue
            attempts.append({"origin": origin, "url": u, "ok": True, "error": ""})
            return {"path": str(dest), "size": dest.stat().st_size, "sha256": _sha256_file(dest),
                    "url": u, "error": "", "attempts": attempts}
        last_err = err
        attempts.append({"origin": origin, "url": u, "ok": False, "error": err})
    return {"path": "", "size": 0, "sha256": "", "url": "", "error": last_err or "下载失败",
            "attempts": attempts}


# auto-generated hints -------------------------------------------------------
def _read_text(p: Path, limit: int = 100_000) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace")[:limit]
    except Exception:
        return ""


def detect_stack(root: Path) -> list[dict[str, str]]:
    """Detect stacks by manifest files. Mirrors what most READMEs assume."""
    out: list[dict[str, str]] = []

    def add(name: str, runtime: str, install: str, run: str, detected_by: str):
        out.append({"name": name, "runtime": runtime, "install": install, "run": run,
                    "detected_by": detected_by})

    pyproject = root / "pyproject.toml"
    req = root / "requirements.txt"
    setup = root / "setup.py"
    if pyproject.exists() or req.exists() or setup.exists():
        if pyproject.exists() and "poetry" in _read_text(pyproject):
            add("Python (Poetry)", "Python 3.10+（请以 pyproject.toml 的 requires-python 为准）",
                "pip install poetry && poetry install", "poetry run <入口>", "pyproject.toml")
        elif req.exists():
            add("Python", "Python 3.10+（请以 README 为准）", "pip install -r requirements.txt",
                "python <入口>", "requirements.txt")
        else:
            add("Python", "Python 3.10+（请以 README 为准）", "pip install -e .", "python <入口>", "pyproject.toml/setup.py")
    if (root / "package.json").exists():
        txt = _read_text(root / "package.json")
        pkgmgr = "pnpm" if (root / "pnpm-lock.yaml").exists() else (
            "yarn" if (root / "yarn.lock").exists() else "npm")
        if pkgmgr == "pnpm":
            add("Node.js", "Node.js 18+", "pnpm install", "pnpm run dev 或 pnpm run start", "package.json + pnpm-lock.yaml")
        elif pkgmgr == "yarn":
            add("Node.js", "Node.js 18+", "yarn install", "yarn dev 或 yarn start", "package.json + yarn.lock")
        else:
            add("Node.js", "Node.js 18+", "npm install", "npm run dev 或 npm start", "package.json")
        if "electron" in txt:
            out[-1]["run"] += "  (Electron 应用，依赖较重)"
    if (root / "Cargo.toml").exists():
        add("Rust", "Rust stable（rustup 安装）", "cargo build --release", "cargo run --release", "Cargo.toml")
    if (root / "go.mod").exists():
        add("Go", "Go 1.20+", "go mod download", "go run ./...", "go.mod")
    if (root / "Gemfile").exists():
        add("Ruby", "Ruby 3.x", "bundle install", "bundle exec ruby <入口>", "Gemfile")
    if (root / "composer.json").exists():
        add("PHP", "PHP 8.1+", "composer install", "php <入口>", "composer.json")
    if (root / "pom.xml").exists() or (root / "build.gradle").exists() or (root / "build.gradle.kts").exists():
        add("Java/JVM", "JDK 17+", "mvn package  /  ./gradlew build", "java -jar <包>", "pom.xml/build.gradle")
    if (root / "Makefile").exists():
        out.append({"name": "Makefile 可用", "runtime": "", "install": "", "run": "make（先看 Makefile 目标）",
                    "detected_by": "Makefile"})
    return out


def _extract_readme_commands(readme: str) -> list[str]:
    """Pull fenced code blocks that look like install/run commands."""
    cmds: list[str] = []
    for block in re.findall(r"```[a-zA-Z0-9_+-]*\n(.*?)```", readme, re.S):
        for line in block.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if re.match(r"(npm|pnpm|yarn|pip|pipx|uv|cargo|go |brew|apt|winget|choco|git clone|docker|python|node|make|bundle|composer|\./|npx|deno|bun)\b", line):
                if len(line) <= 200 and line not in cmds:
                    cmds.append(line)
            if len(cmds) >= 8:
                return cmds
    return cmds


def analyze_archive(archive: Path) -> dict[str, Any]:
    """Peek inside a downloaded archive so the user knows what to run.

    Safe by design: listing only, no extraction. Detects:
    - an executable at/near the root (the "run this" file)
    - whether the zip is a source tarball (has Cargo.toml/package.json…)
    - installers (.msi/.exe setup) vs portable archives
    """
    out: dict[str, Any] = {"entries": [], "run": [], "is_source": False, "kind": "archive"}
    lower = archive.name.lower()
    try:
        if lower.endswith(".zip"):
            import zipfile
            with zipfile.ZipFile(archive) as z:
                names = z.namelist()
        elif lower.endswith((".tar.gz", ".tgz")):
            import tarfile
            with tarfile.open(archive) as t:
                names = t.getnames()
        else:
            # A bare executable (yt-dlp.exe, a portable .exe) — tell the user
            # exactly what to run, and remember the archive path if it was
            # a source or installer.
            if lower.endswith(".exe"):
                out["run"] = [archive.name]
                out["kind"] = "exe"
            elif lower.endswith(".msi"):
                out["kind"] = "msi"
                out["run"] = [archive.name]
            return out
    except Exception as e:
        out["error"] = f"读取压缩包失败: {e}"
        return out
    out["entries"] = [n for n in names if not n.endswith("/")][:20]
    exes = [n for n in names if n.lower().endswith((".exe", ".bat", ".cmd", ".ps1"))
            and not n.endswith("/")]
    # Prefer shallow executables (fewer path separators = closer to root)
    exes.sort(key=lambda n: (n.count("/") + n.count("\\"), len(n)))
    out["run"] = exes[:5]
    manifests = {"Cargo.toml", "package.json", "requirements.txt", "pyproject.toml",
                 "go.mod", "setup.py", "Makefile"}
    out["is_source"] = any(Path(n).name in manifests for n in names)
    return out


def _check_runtime(name: str) -> dict[str, str | None]:
    exes = {
        "Python": ["python", "python3"],
        "Node.js": ["node"],
        "Rust": ["cargo", "rustc"],
        "Go": ["go"],
        "git": ["git"],
        "Ruby": ["ruby"],
        "PHP": ["php"],
        "Java/JVM": ["java"],
        "Makefile 可用": ["make"],
    }.get(name, [name])
    for e in exes:
        p = paths.which(e)
        if p:
            try:
                out = subprocess.run([p, "--version"], capture_output=True, text=True, timeout=8)
                line = (out.stdout or out.stderr).strip().splitlines()[0] if (out.stdout or out.stderr) else ""
                return {"path": p, "version": line[:120]}
            except Exception:
                return {"path": p, "version": None}
    return {"path": None, "version": None}


def generate_hints(full_name: str, root: Path, repo: dict[str, Any] | None = None,
                   archive: Path | None = None, readme_fallback: str = "") -> dict[str, Any]:
    """Write 使用说明.md next to the downloaded item and return the hint dict.

    Two shapes:
    - source clone (root is the repo): detect stacks from manifests, extract
      commands from its README.
    - release asset (archive passed): peek inside without extracting, list
      what to run, and use the repo README only if there is no local one.
    """
    stacks = detect_stack(root)
    readme_path = None
    for n in ("README.md", "readme.md", "README_zh.md", "README.zh-CN.md", "README.rst", "README"):
        p = root / n
        if p.exists():
            readme_path = p
            break
    readme = _read_text(readme_path) if readme_path else readme_fallback
    cmds = _extract_readme_commands(readme)
    checks = []
    for s in stacks:
        chk = _check_runtime(s["name"])
        chk["name"] = s["name"]
        checks.append(chk)
    archive_info = analyze_archive(archive) if archive else None
    github_url = (repo or {}).get("html_url") or f"https://github.com/{full_name}"
    lines: list[str] = []
    lines.append(f"# {full_name} 使用说明\n")
    lines.append(f"- 仓库地址：{github_url}")
    lines.append(f"- 本地位置：`{root}`")
    if archive:
        lines.append(f"- 下载文件：`{archive.name}`")
    if (repo or {}).get("language"):
        lines.append(f"- 主要语言：{repo['language']}")
    lines.append("")
    if archive_info:
        if archive_info.get("error"):
            lines.append(f"> {archive_info['error']}\n")
        if archive_info.get("run"):
            if archive_info.get("kind") == "exe":
                lines.append("## 直接运行\n")
                lines.append(f"- `{archive_info['run'][0]}`（已下载，可直接运行；这是命令行工具，需要在终端里执行）")
            else:
                lines.append("## 压缩包里的可执行文件\n")
                for r in archive_info["run"]:
                    lines.append(f"- `{r}`")
                lines.append("")
                lines.append("解压后运行上面的文件（`.exe` 双击即可；`.bat`/`.ps1` 需要先读内容再执行）。")
            lines.append("")
        if archive_info.get("is_source"):
            lines.append("> 这看起来是源码包，需要按下面的技术栈安装和构建。\n")
        if archive_info.get("entries"):
            lines.append("控制台版工具通常直接运行其中的可执行文件；如果没有，请查看仓库 README。\n")
    if stacks:
        lines.append("## 识别到的技术栈\n")
        for s in stacks:
            lines.append(f"- **{s['name']}**（来源：{s['detected_by']}）")
            lines.append(f"  - 安装：`{s['install']}`")
            lines.append(f"  - 运行：`{s['run']}`")
        lines.append("")
        lines.append("## 本机环境检测\n")
        for c in checks:
            if c.get("path"):
                lines.append(f"- {c['name']}：已安装 — {c.get('version') or '版本未知'}")
            else:
                lines.append(f"- {c['name']}：未检测到，请先安装")
        lines.append("")
    if cmds:
        lines.append("## README 中的安装/运行命令（原文摘录，请以 README 为准）\n")
        lines.append("```")
        lines.extend(cmds)
        lines.append("```\n")
    lines.append("## 下一步\n")
    lines.append("1. 打开仓库 README 核对上面的命令（尤其是环境变量与配置步骤）。")
    lines.append("2. 需要图形界面或安装包时，回到 ToolRadar 项目详情页查看 Releases。")
    lines.append("3. 命令均为仓库作者的说明，运行前请确认来源与内容。")
    lines.append("")
    hints_path = root / "使用说明.md"
    try:
        hints_path.write_text("\n".join(lines), encoding="utf-8")
    except Exception:
        pass
    return {
        "full_name": full_name, "root": str(root), "github_url": github_url,
        "stacks": stacks, "checks": checks, "commands": cmds,
        "hints_path": str(hints_path), "language": (repo or {}).get("language", ""),
        "archive": archive_info,
    }


# clone ---------------------------------------------------------------------
def _git() -> str:
    g = paths.which("git")
    if not g:
        raise DownloadError("未找到 git。请先安装 Git for Windows，或改为只下载 Release 资产。")
    return g


def clone_repo(full_name: str, cfg: Config, progress: Any = None,
               cancel: threading.Event | None = None, depth: int = 1, timeout: int = 600) -> dict[str, Any]:
    """Shallow-clone into <target>/<owner>__<repo>. Uses --depth 1 (fast, small)."""
    safe = full_name.replace("/", "__")
    base = Path(cfg.target_dir) / safe
    # Exactly one checkout per repo; download the requested flavor first
    # (the user wants it NOW), then put the shallow copy in `<base>/repo/`
    # and run git inside that directory. `git clone URL dest/repo` is
    # finicky across git versions; `git -C` is not.
    src_dir = base / "repo"
    if not base.exists() or not any(base.iterdir()):
        base.mkdir(parents=True, exist_ok=True)
        cmd = [_git(), "clone", "--depth", str(depth), "--single-branch",
               f"https://github.com/{full_name}.git", str(src_dir)]
    elif (src_dir / ".git").exists():
        cmd = [_git(), "-C", str(src_dir), "pull", "--ff-only", "--depth", "1"]
    else:
        # Flavor chosen first: fetch a shallow copy into `<base>/repo`
        cmd = [_git(), "clone", "--depth", str(depth), "--single-branch",
               f"https://github.com/{full_name}.git", str(src_dir)]
    base = src_dir if cmd[1:2] != ["-C"] else src_dir
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace", env=env)
        out_lines: list[str] = []
        while True:
            if cancel and cancel.is_set():
                proc.kill()
                raise DownloadError("已取消")
            line = proc.stdout.readline() if proc.stdout else ""
            if line:
                out_lines.append(line.rstrip())
                if progress:
                    progress(-1, 0, line.strip()[:200])
            if proc.poll() is not None:
                break
        if proc.returncode != 0:
            raise DownloadError("git 失败：" + " | ".join(out_lines[-3:])[:500])
    except FileNotFoundError:
        raise DownloadError("git 不可用")
    if not base.exists():
        raise DownloadError("clone 后目录不存在")
    return {"path": str(base)}


def trigger(full_name: str, kind: str, cfg: Config, asset_name: str = "",
            progress: Any = None, cancel: threading.Event | None = None) -> dict[str, Any]:
    """The one-call download entry that records state in DB.

    kind: "release" (download installer asset) or "source" (shallow clone).
    """
    conn = db.connect()
    try:
        repo = db.get_repo(conn, full_name) or {}
        if kind == "release":
            client = GitHubClient(cfg)
            release = client.get_latest_release(full_name)
            if not release:
                return {"ok": False, "error": "该仓库没有 Release"}
            assets = []
            for a in release.get("assets") or []:
                c = classify_asset(a["name"])
                assets.append({
                    "name": a["name"], "size": a.get("size", 0),
                    "browser_download_url": a["browser_download_url"],
                    "sha256": (a.get("digest") or "").replace("sha256:", ""),
                    "platform": c["platform"], "arch": c["arch"], "kind": c["kind"],
                    "meta": c["meta"],
                })
            asset = next((a for a in assets if a["name"] == asset_name), None) or pick_best_asset(assets)
            if not asset:
                return {"ok": False, "error": "没有可用的下载资产"}
            cur = conn.execute(
                """INSERT INTO downloads(full_name, asset_name, url, size, tag, status, started_at)
                   VALUES(?,?,?,?,?,?,?)""",
                (full_name, asset["name"], asset["browser_download_url"], asset.get("size", 0),
                 release.get("tag_name", ""), "running", db.now_iso()),
            )
            dl_id = cur.lastrowid
            conn.commit()
            res = download_asset(full_name, asset, cfg, progress=progress, cancel=cancel)
            if res["error"]:
                conn.execute("UPDATE downloads SET status='failed', error=?, finished_at=? WHERE id=?",
                             (res["error"], db.now_iso(), dl_id))
                conn.commit()
                return {"ok": False, "error": res["error"], "attempts": res.get("attempts") or []}
            conn.execute(
                "UPDATE downloads SET status='done', local_path=?, size=?, sha256=?, finished_at=? WHERE id=?",
                (res["path"], res["size"], res["sha256"], db.now_iso(), dl_id),
            )
            # Generate hints in the download folder
            root = Path(res["path"]).parent
            try:
                readme = client.get_readme(full_name)[:60_000]
            except Exception:
                readme = ""
            hints = generate_hints(full_name, root, repo, archive=Path(res["path"]),
                                   readme_fallback=readme)
            hints["kind"] = "release"
            conn.execute("UPDATE repos SET downloaded_at=?, download_path=?, hints=? WHERE full_name=?",
                         (db.now_iso(), res["path"], json.dumps(hints, ensure_ascii=False), full_name))
            db.record_feedback(conn, full_name, "download")
            conn.commit()
            from . import updates as _updates
            _updates.record_installed(full_name, "release", asset.get("name", ""),
                                      release.get("tag_name", ""), res["path"])
            return {"ok": True, "path": res["path"], "hints": hints, "download_id": dl_id}
        elif kind == "source":
            cur = conn.execute(
                "INSERT INTO downloads(full_name, asset_name, url, status, started_at) VALUES(?,?,?,?,?)",
                (full_name, "source", f"https://github.com/{full_name}", "running", db.now_iso()),
            )
            dl_id = cur.lastrowid
            conn.commit()
            res = clone_repo(full_name, cfg, progress=progress, cancel=cancel)
            root = Path(res["path"])
            hints = generate_hints(full_name, root, repo)
            hints["kind"] = "source"
            conn.execute(
                "UPDATE downloads SET status='done', local_path=?, finished_at=? WHERE id=?",
                (str(root), db.now_iso(), dl_id),
            )
            conn.execute("UPDATE repos SET downloaded_at=?, download_path=?, hints=? WHERE full_name=?",
                         (db.now_iso(), str(root), json.dumps(hints, ensure_ascii=False), full_name))
            db.record_feedback(conn, full_name, "download")
            conn.commit()
            from . import updates as _updates
            try:
                sha = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"],
                                     capture_output=True, text=True, timeout=15).stdout.strip()[:40]
            except Exception:
                sha = ""
            _updates.record_installed(full_name, "source", "", "", str(root), sha)
            return {"ok": True, "path": str(root), "hints": hints, "download_id": dl_id}
        return {"ok": False, "error": f"未知下载类型: {kind}"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    finally:
        conn.close()


def list_assets(full_name: str, cfg: Config) -> dict[str, Any]:
    """Fetch latest release assets annotated for the current platform."""
    client = GitHubClient(cfg)
    try:
        release = client.get_latest_release(full_name)
    except GitHubError as e:
        return {"error": str(e), "assets": [], "tag": ""}
    if not release:
        return {"error": "", "assets": [], "tag": "", "has_release": False}
    plat, arch = current_platform()
    assets = []
    for a in release.get("assets") or []:
        c = classify_asset(a["name"])
        assets.append({
            "name": a["name"], "size": a.get("size", 0),
            "url": a.get("browser_download_url"),
            "platform": c["platform"], "arch": c["arch"], "kind": c["kind"],
            "meta": c["meta"], "recommended": False,
        })
    best = pick_best_asset(assets)
    if best:
        best["recommended"] = True
    return {"error": "", "has_release": True, "tag": release.get("tag_name", ""),
            "name": release.get("name", ""), "published_at": release.get("published_at", ""),
            "platform": plat, "arch": arch, "assets": assets}
