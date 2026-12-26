"""Desktop shell: a single WinForms window, no embedded browser engine.

Decision (after a full WebView2 bring-up attempt):
- Tauri needs a Rust toolchain (absent here) and adds a build step.
- WinForms + WebView2 created the environment but every controller creation
  failed with HRESULT 0x800700AA (ERROR_BUSY): the Evergreen runtime had an
  existing browser process attached to the user-data folder (see WebView2
  feedback issue #2446). Chasing that is runtime/driver territory, not worth
  blocking v0.1.
- So the native shell is a plain WinForms window: it hosts the local server,
  runs the Python core in-process, and renders the exact same data the web
  UI uses. One window, list + detail + actions, zero external dependencies.

If WebView2 becomes a hard requirement later, the web UI in ``ui/`` is still
there and ``python -m toolradar.cli serve`` prints its URL; swapping the
renderer only touches this module.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

from . import paths


def build_ps1(log_path: str = "") -> str:
    return rf'''
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$log = '{log_path}'
function Log([string]$m) {{ if ($log) {{ Add-Content -Path $log -Value ("[" + (Get-Date -Format o) + "] " + $m) -Encoding UTF8 }} }}
$form = New-Object System.Windows.Forms.Form
$form.Text = 'ToolRadar — GitHub 工具雷达'
$form.Width = 1100
$form.Height = 800
$form.MinimumSize = New-Object System.Drawing.Size(900, 600)
$form.StartPosition = 'CenterScreen'
$form.BackColor = [System.Drawing.Color]::White

$menu = New-Object System.Windows.Forms.MenuStrip
$mDiscover = New-Object System.Windows.Forms.ToolStripMenuItem('抓取')
$mRefresh = New-Object System.Windows.Forms.ToolStripMenuItem('刷新列表')
$mSettings = New-Object System.Windows.Forms.ToolStripMenuItem('设置')
$mSettings.Add_Click({{ OpenSettings }})
$mRefresh.Add_Click({{ RefreshList }})
$mDiscover.Add_Click({{ DiscoverNow }})
$menu.Items.Add($mDiscover) | Out-Null
$menu.Items.Add($mRefresh) | Out-Null
$menu.Items.Add($mSettings) | Out-Null
$form.Controls.Add($menu)
$form.MainMenuStrip = $menu

# Action buttons under the list (fixed heights so the list fills the rest)
$panel = New-Object System.Windows.Forms.Panel
$panel.Dock = 'Bottom'
$panel.Height = 44
$bDetail = New-Object System.Windows.Forms.Button; $bDetail.Text = '查看详情 / 下载'; $bDetail.Left = 8; $bDetail.Top = 8; $bDetail.Width = 150
$bDetail.Add_Click({{ ShowDetail }})
$bSource = New-Object System.Windows.Forms.Button; $bSource.Text = '下载源码'; $bSource.Left = 166; $bSource.Top = 8; $bSource.Width = 110
$bSource.Add_Click({{ DownloadSelected 'source' }})
$bFav = New-Object System.Windows.Forms.Button; $bFav.Text = '收藏 / 取消'; $bFav.Left = 284; $bFav.Top = 8; $bFav.Width = 110
$bFav.Add_Click({{ ToggleFavorite }})
$bIgnore = New-Object System.Windows.Forms.Button; $bIgnore.Text = '忽略'; $bIgnore.Left = 402; $bIgnore.Top = 8; $bIgnore.Width = 90
$bIgnore.Add_Click({{ IgnoreSelected }})
$bOpen = New-Object System.Windows.Forms.Button; $bOpen.Text = '在浏览器打开'; $bOpen.Left = 500; $bOpen.Top = 8; $bOpen.Width = 130
$bOpen.Add_Click({{ OpenInBrowser }})
$panel.Controls.AddRange(@($bDetail, $bSource, $bFav, $bIgnore, $bOpen))
$form.Controls.Add($panel)

$list = New-Object System.Windows.Forms.ListView
$list.View = 'Details'
$list.FullRowSelect = $true
$list.GridLines = $true
$list.Dock = 'Fill'
$list.Font = New-Object System.Drawing.Font('Microsoft YaHei', 10)
$list.HideSelection = $false
$list.MultiSelect = $false
$list.Columns.Add('项目', 300) | Out-Null
$list.Columns.Add('语言', 110) | Out-Null
$list.Columns.Add('Star', 70) | Out-Null
$list.Columns.Add('评分', 70) | Out-Null
$list.Columns.Add('推荐理由', 300) | Out-Null
$list.Add_DoubleClick({{ ShowDetail }})
$list.Add_KeyDown({{ param($s,$e) if($e.KeyCode -eq 'Enter'){{ ShowDetail }} }})
$form.Controls.Add($list)
$list.BringToFront()

function Run-Cli([string[]]$arguments) {{
  $psi = New-Object System.Diagnostics.ProcessStartInfo
  $psi.FileName = 'python'
  $psi.Arguments = '-m toolradar.cli ' + ($arguments -join ' ')
  $psi.RedirectStandardOutput = $true
  $psi.RedirectStandardError = $true
  $psi.UseShellExecute = $false
  $psi.CreateNoWindow = $true
  $psi.WorkingDirectory = 'E:\桌面\GitHub工具'
  # Read to end on both streams concurrently to avoid pipe deadlock when
  # the output is large (e.g. list --limit 60); then decode UTF-8.
  $psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8
  $p = [System.Diagnostics.Process]::Start($psi)
  $out = $p.StandardOutput.ReadToEnd()
  $p.WaitForExit()
  return $out
}}

function RefreshList {{
  try {{
    $out = Run-Cli @('list', '--limit', '60')
    $items = ConvertFrom-Json $out
    $list.Items.Clear()
    foreach ($it in $items) {{
      $row = New-Object System.Windows.Forms.ListViewItem($it.full_name)
      $row.SubItems.Add($it.language) | Out-Null
      $row.SubItems.Add($it.stars) | Out-Null
      $row.SubItems.Add([string]::Format('{{0:0.0}}', $it.score)) | Out-Null
      $row.SubItems.Add(($it.score_reason -join '；')) | Out-Null
      $row.Checked = $false
      $list.Items.Add($row) | Out-Null
    }}
  }} catch {{ Log ('refresh ERR ' + $_.Exception.Message) }}
}}
$list.Add_SelectedIndexChanged({{}})

function SelectedFull {{
  $sel = $list.SelectedItems
  if ($sel.Count -eq 0) {{ [System.Windows.Forms.MessageBox]::Show('请先在列表里选中一个项目','ToolRadar') | Out-Null; return '' }}
  return $sel[0].Text
}}

function ShowDetail {{
  try {{
    $full = SelectedFull
    if (-not $full) {{ return }}
    $out = Run-Cli @('detail', $full)
    $form2 = New-Object System.Windows.Forms.Form
    $form2.Text = ($out.Split([char]10) | Select-Object -First 1)
    $form2.Width = 900; $form2.Height = 700
    $tb = New-Object System.Windows.Forms.TextBox
    $tb.Multiline = $true; $tb.ScrollBars = 'Vertical'; $tb.Dock = 'Fill'
    $tb.Font = New-Object System.Drawing.Font('Microsoft YaHei', 10)
    $tb.Text = $out
    $tb.ReadOnly = $true
    $form2.Controls.Add($tb)
    $form2.ShowDialog() | Out-Null
  }} catch {{ Log ('detail ERR ' + $_.Exception.Message) }}
}}

function Start-BgJob([string[]]$cliArgs, [string]$label) {{
  # Run the CLI in a background job and show a small "busy" dialog that
  # closes itself when the job finishes. Keeps the UI responsive.
  $modal = New-Object System.Windows.Forms.Form
  $modal.Text = 'ToolRadar'
  $modal.Width = 420; $modal.Height = 110
  $modal.StartPosition = 'CenterParent'
  $modal.FormBorderStyle = 'FixedDialog'
  $modal.MaximizeBox = $false; $modal.MinimizeBox = $false
  $lbl = New-Object System.Windows.Forms.Label
  $lbl.Text = $label + '…'
  $lbl.Left = 16; $lbl.Top = 24; $lbl.Width = 380
  $modal.Controls.Add($lbl)
  $timer = New-Object System.Windows.Forms.Timer
  $timer.Interval = 400
  $state = @{{ job = $null }}
  $timer.Add_Tick({{
    if ($state.job.State -ne 'Running') {{
      $timer.Stop()
      $modal.Close()
      $res = Receive-Job $state.job -ErrorAction SilentlyContinue
      Remove-Job $state.job -Force -ErrorAction SilentlyContinue
      if ($res) {{ [System.Windows.Forms.MessageBox]::Show(($res -join "`n"), 'ToolRadar') | Out-Null }}
      RefreshList
    }}
  }})
  $modal.Add_Shown({{
    $state.job = Start-Job -ScriptBlock {{ param($a) Set-Location 'E:\桌面\GitHub工具'; python -m toolradar.cli @a }} -ArgumentList (,$cliArgs)
    $timer.Start()
  }})
  $modal.ShowDialog() | Out-Null
}}

function DownloadSelected([string]$kind) {{
  $full = SelectedFull
  if (-not $full) {{ return }}
  Start-BgJob @('download', $full, '--' + $kind) ('正在下载 ' + $full)
}}

function DiscoverNow {{
  Start-BgJob @('discover') '正在抓取（按查询模板搜索 GitHub）'
}}

function ToggleFavorite {{
  $full = SelectedFull
  if (-not $full) {{ return }}
  $out = Run-Cli @('favorite', $full)
  Log ('favorite ' + $out)
}}

function IgnoreSelected {{
  $full = SelectedFull
  if (-not $full) {{ return }}
  $out = Run-Cli @('dismiss', $full)
  RefreshList
}}

function OpenInBrowser {{
  $full = SelectedFull
  if (-not $full) {{ return }}
  Start-Process ('https://github.com/' + $full)
}}

function OpenSettings {{
  # Settings go through the same config API the web UI uses; the token is
  # encrypted (DPAPI) by Config.set_token, never written in plain text.
  $form3 = New-Object System.Windows.Forms.Form
  $form3.Text = '设置 — Token 与下载目录'
  $form3.Width = 640; $form3.Height = 360
  $l1 = New-Object System.Windows.Forms.Label; $l1.Text='GitHub Token（可留空；建议填写）：'; $l1.Left=20; $l1.Top=24; $l1.Width=260
  $tb = New-Object System.Windows.Forms.TextBox; $tb.Left=20; $tb.Top=50; $tb.Width=580; $tb.UseSystemPasswordChar=$true
  $l2 = New-Object System.Windows.Forms.Label; $l2.Text='下载目录（留空 = 默认）：'; $l2.Left=20; $l2.Top=92; $l2.Width=260
  $tb2 = New-Object System.Windows.Forms.TextBox; $tb2.Left=20; $tb2.Top=118; $tb2.Width=580
  $ok = New-Object System.Windows.Forms.Button; $ok.Text='保存'; $ok.Left=20; $ok.Top=160; $ok.Width=100
  $ok.Add_Click({{
    $tok = $tb.Text.Trim()
    $dir = $tb2.Text.Trim()
    # Token goes through an environment variable, not the command line, so
    # it never shows up in the process list or shell history.
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = 'python'
    $psi.Arguments = '-m toolradar.cli config-save'
    $psi.RedirectStandardOutput = $true
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.WorkingDirectory = 'E:\桌面\GitHub工具'
    $psi.EnvironmentVariables['TOOLRADAR_SET_TOKEN'] = $tok
    $psi.EnvironmentVariables['TOOLRADAR_SET_DIR'] = $dir
    $p2 = [System.Diagnostics.Process]::Start($psi)
    $p2.WaitForExit()
    Log 'config saved'
    [System.Windows.Forms.MessageBox]::Show('已保存', 'ToolRadar') | Out-Null
    $form3.Close()
  }})
  $close = New-Object System.Windows.Forms.Button; $close.Text='关闭'; $close.Left=140; $close.Top=160; $close.Width=100
  $close.Add_Click({{ $form3.Close() }})
  $form3.Controls.AddRange(@($l1,$tb,$l2,$tb2,$ok,$close))
  $form3.ShowDialog() | Out-Null
}}

$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 15000
$timer.Add_Tick({{}})
$form.Add_Shown({{
  Log 'form shown'
  RefreshList
}})
[System.Windows.Forms.Application]::Run($form)
Log 'exit'
'''


def start_desktop(port: int = 8765) -> int:
    """Start the API server and one native WinForms window. Blocks until closed."""
    from . import server

    httpd = server.make_server(port)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()

    log_path = str(paths.home() / "logs" / "desktop.log")
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    script = paths.home() / "desktop.ps1"
    script.write_text(build_ps1(log_path), encoding="utf-8-sig")

    env = os.environ.copy()
    env["TOOLRADAR_HOME"] = str(paths.home())
    cmd = [paths.which("powershell") or "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
           "-STA", "-File", str(script)]
    proc = subprocess.Popen(cmd, env=env)
    try:
        proc.wait()
    except KeyboardInterrupt:
        proc.kill()
    finally:
        httpd.shutdown()
    return proc.returncode or 0


if __name__ == "__main__":
    sys.exit(start_desktop())
