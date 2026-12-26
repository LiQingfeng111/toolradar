using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace ToolRadarShell;

/// <summary>
/// ToolRadar desktop shell: a WebView2 window that hosts the local UI.
///
/// Division of labor (ADR-002):
/// - Python core + local HTTP API: data, discovery, download, hints, MCP.
/// - This shell: window, WebView2, native dialogs, opening local folders.
///   Everything in the UI is the same ui/ page the browser shell uses.
/// - Handshake: start `python -m toolradar.cli serve --port 0`, read the
///   second stdout line (JSON with port + token), navigate WebView2 to
///   http://127.0.0.1:PORT/#token=TOKEN.
/// </summary>
public static class Program
{
    private static Process? _server;
    private static string _repoRoot = "";
    private static string _token = "";

    [STAThread]
    public static int Main(string[] args)
    {
        ApplicationConfiguration.Initialize();
        _repoRoot = FindRepoRoot();
        // Start the Python sidecar first so we have port + token.
        if (!StartServer(out int port, out string token, out string err))
        {
            MessageBox.Show("ToolRadar 后端启动失败：\n" + err, "ToolRadar",
                MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
        _token = token;
        Application.ApplicationExit += (_, _) => StopServer();
        Application.SetUnhandledExceptionMode(UnhandledExceptionMode.CatchException);
        Application.ThreadException += (_, e) => MessageBox.Show(e.Exception.ToString(), "ToolRadar");

        var form = new MainForm(port, token);
        Application.Run(form);
        StopServer();
        return 0;
    }

    private static string FindRepoRoot()
    {
        // Exe lives in apps/shell/bin/... ; repo root is 4-5 levels up.
        var dir = AppContext.BaseDirectory;
        for (int i = 0; i < 8 && dir != null; i++)
        {
            if (File.Exists(Path.Combine(dir, "toolradar", "cli.py")))
                return dir;
            dir = Path.GetDirectoryName(dir.TrimEnd(Path.DirectorySeparatorChar));
        }
        // Fallback: env override, else let python -m find the package itself.
        return Environment.GetEnvironmentVariable("TOOLRADAR_ROOT") ?? AppContext.BaseDirectory;
    }

    private static bool StartServer(out int port, out string token, out string error)
    {
        port = 0; token = ""; error = "";
        try
        {
            // Prefer the bundled sidecar (toolradar-core.exe next to this
            // exe) so packaged users don't need Python. Dev fallback:
            // `python -m toolradar.cli serve` against the repo root.
            var bundled = Path.Combine(AppContext.BaseDirectory, "toolradar-core.exe");
            string fileName, arguments, workDir;
            if (File.Exists(bundled))
            {
                fileName = bundled;
                arguments = "--serve";
                workDir = AppContext.BaseDirectory;
            }
            else
            {
                fileName = "python";
                arguments = "-m toolradar.cli serve --port 0";
                workDir = _repoRoot;
            }
            var psi = new ProcessStartInfo
            {
                FileName = fileName,
                Arguments = arguments,
                WorkingDirectory = workDir,
                UseShellExecute = false,
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                CreateNoWindow = true,
                StandardOutputEncoding = Encoding.UTF8,
                StandardErrorEncoding = Encoding.UTF8,
            };
            psi.Environment["PYTHONIOENCODING"] = "utf-8";
            // The shell's Python sidecar must use the SAME data home as the
            // user's normal CLI runs; paths.py picks %LOCALAPPDATA%\ToolRadar
            // by default, so we only pass it through when the parent set it
            // (dev / isolated tests).
            var home = Environment.GetEnvironmentVariable("TOOLRADAR_HOME");
            if (!string.IsNullOrEmpty(home))
                psi.Environment["TOOLRADAR_HOME"] = home;

            // File-based handshake: we hand the sidecar a private path and it
            // writes {port, token} there atomically. No stdout parsing, no
            // blocking reads (the packaged exe and pipes are both happier).
            var hs = Path.Combine(Path.GetTempPath(),
                $"toolradar-{Environment.ProcessId}-{Guid.NewGuid():N}.json");
            psi.Environment["TOOLRADAR_HANDSHAKE"] = hs;
            _server = Process.Start(psi);
            if (_server == null) { error = "后端进程未启动"; return false; }

            var deadline = DateTime.UtcNow.AddSeconds(25);
            while (DateTime.UtcNow < deadline)
            {
                if (File.Exists(hs))
                {
                    try
                    {
                        var txt = File.ReadAllText(hs).Trim();
                        if (txt.Length > 0)
                        {
                            using var doc = JsonDocument.Parse(txt);
                            port = doc.RootElement.GetProperty("port").GetInt32();
                            token = doc.RootElement.GetProperty("token").GetString() ?? "";
                            try { File.Delete(hs); } catch { }
                            if (port > 0 && token.Length > 0) return true;
                        }
                    }
                    catch { /* partial write; retry */ }
                }
                if (_server.HasExited)
                {
                    error = "后端进程提前退出：" + _server.StandardError.ReadToEnd().Trim();
                    return false;
                }
                Thread.Sleep(100);
            }
            error = "等待后端握手超时。请确认已安装 Python 3.10+，或使用打包版（toolradar-core.exe）。";
            return false;
        }
        catch (Exception ex)
        {
            error = ex.Message;
            return false;
        }
    }

    private static void StopServer()
    {
        try
        {
            if (_server != null && !_server.HasExited)
                _server.Kill(entireProcessTree: true);
        }
        catch { /* best effort */ }
    }

    public static string Token => _token;
    public static string RepoRoot => _repoRoot;
}

public sealed class MainForm : Form
{
    private readonly WebView2 _web;
    private readonly int _port;
    private readonly string _token;
    private readonly Button _openFolder = new() { Text = "打开下载目录", AutoSize = true };

    public MainForm(int port, string token)
    {
        _port = port; _token = token;
        Text = "ToolRadar — GitHub 工具雷达";
        Width = 1280; Height = 860; MinimumSize = new Size(960, 640);
        StartPosition = FormStartPosition.CenterScreen;
        BackColor = Color.White;

        // A slim top bar: back / reload / open download folder.
        var bar = new Panel { Dock = DockStyle.Top, Height = 36, BackColor = Color.FromArgb(246, 247, 249) };
        var back = new Button { Text = "← 返回", Left = 6, Top = 4, Width = 72, Height = 28 };
        var reload = new Button { Text = "刷新", Left = 82, Top = 4, Width = 56, Height = 28 };
        _openFolder.Top = 4; _openFolder.Left = 144; _openFolder.Height = 28;
        back.Click += (_, _) => { if (_web.CoreWebView2?.CanGoBack == true) _web.CoreWebView2.GoBack(); };
        reload.Click += (_, _) => _web.CoreWebView2?.Reload();
        _openFolder.Click += (_, _) => OpenDownloadFolder();
        bar.Controls.AddRange(new Control[] { back, reload, _openFolder });

        _web = new WebView2 { Dock = DockStyle.Fill };
        Controls.Add(_web);
        Controls.Add(bar);

        Load += async (_, _) => await InitAsync();
    }

    private async Task InitAsync()
    {
        try
        {
            // A dedicated user-data folder for our app (never shared with
            // other WebView2 users on the machine — that was the ERROR_BUSY
            // cause in ADR-001).
            var ud = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "ToolRadar", "webview2-data");
            Directory.CreateDirectory(ud);
            var env = await CoreWebView2Environment.CreateAsync(null, ud);
            await _web.EnsureCoreWebView2Async(env);
            _web.CoreWebView2.Settings.AreDefaultContextMenusEnabled = false;
            _web.CoreWebView2.Settings.IsStatusBarEnabled = false;
            _web.CoreWebView2.Settings.AreDevToolsEnabled = true;
            // Diagnostic: log what the page actually loads (helps when the UI
            // shows "加载中…" forever).
            _web.CoreWebView2.NavigationCompleted += (_, e) =>
            {
                var log = Path.Combine(Path.GetTempPath(), "toolradar-shell.log");
                File.AppendAllText(log, $"[{DateTime.Now:O}] nav success={e.IsSuccess} err={e.WebErrorStatus} url={_web.Source}\n");
            };
            _web.CoreWebView2.WebMessageReceived += (_, e) =>
            {
                var msg = e.TryGetWebMessageAsString();
                if (msg == "open-downloads") OpenDownloadFolder();
            };
            _web.CoreWebView2.Navigate($"http://127.0.0.1:{_port}/#token={_token}");
        }
        catch (Exception ex)
        {
            MessageBox.Show("WebView2 初始化失败：\n" + ex.Message, "ToolRadar",
                MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }

    private void OpenDownloadFolder()
    {
        try
        {
            // Ask the API for the effective download dir (same answer as UI).
            var http = new System.Net.Http.HttpClient();
            http.DefaultRequestHeaders.Add("X-ToolRadar-Token", _token);
            var json = http.GetStringAsync($"http://127.0.0.1:{_port}/api/health").GetAwaiter().GetResult();
            using var doc = JsonDocument.Parse(json);
            var dir = doc.RootElement.GetProperty("download_dir").GetString() ?? "";
            if (dir.Length > 0 && Directory.Exists(dir))
                Process.Start(new ProcessStartInfo { FileName = dir, UseShellExecute = true });
            else
                MessageBox.Show("下载目录尚未创建。\n" + dir, "ToolRadar");
        }
        catch (Exception ex)
        {
            MessageBox.Show("打开下载目录失败：" + ex.Message, "ToolRadar");
        }
    }
}
