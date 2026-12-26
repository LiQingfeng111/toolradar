# Build ToolRadar release package into dist/ToolRadar.
#
# Prerequisites:
#   - .NET 8 SDK (to build the C# shell)
#   - Python 3.10+ with PyInstaller (`pip install pyinstaller`)
#
# Output: dist/ToolRadar/{ToolRadar.exe, toolradar-core.exe, WebView2Loader.dll, README.md}
# The resulting folder needs these from the user's machine:
#   - WebView2 Runtime (ships with Windows 10/11 Edge)
#   - .NET 8 Desktop Runtime (default build is standalone: bundles the runtime)
# Pass -FrameworkDependent to produce a ~2 MB shell that needs .NET 8 installed.
param(
    [switch]$FrameworkDependent
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

Write-Host "[1/4] PyInstaller sidecar (toolradar-core.exe)"
python -m PyInstaller --noconfirm --clean toolradar-core.spec | Out-Null
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

Write-Host "[2/4] dotnet publish shell"
$pub = Join-Path $root 'dist\shell'
if (Test-Path $pub) { Remove-Item -Recurse -Force $pub }
$p = @('publish', (Join-Path $root 'apps\shell\ToolRadarShell.csproj'),
       '-c', 'Release', '-r', 'win-x64', '-p:PublishSingleFile=true',
       '-p:DebugType=none', '-o', $pub)
if ($FrameworkDependent) {
    $p += '--self-contained'; $p += 'false'
} else {
    $p += '--self-contained'; $p += 'true'
    $p += '-p:IncludeNativeLibrariesForSelfExtract=true'
}
dotnet @p | Out-Null
if ($LASTEXITCODE -ne 0) { throw "dotnet publish failed" }

Write-Host "[3/4] Assemble dist/ToolRadar"
$dst = Join-Path $root 'dist\ToolRadar'
if (Test-Path $dst) { Remove-Item -Recurse -Force $dst }
New-Item -ItemType Directory -Path $dst | Out-Null
Copy-Item (Join-Path $root 'dist\toolradar-core.exe') $dst
Copy-Item (Join-Path $pub 'ToolRadar.exe') $dst
if (Test-Path (Join-Path $pub 'WebView2Loader.dll')) {
    Copy-Item (Join-Path $pub 'WebView2Loader.dll') $dst
}
Copy-Item (Join-Path $root 'README.md') $dst

Write-Host "[4/4] Done"
Get-ChildItem $dst | Format-Table Name, Length
