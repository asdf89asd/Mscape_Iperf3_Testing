param(
    [switch]$InstallBuildDeps,
    [switch]$SkipBundleIperf3
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $Root

if ($InstallBuildDeps) {
    python -m pip install --upgrade pyinstaller PySide6 psutil
}

python -m PyInstaller --version *> $null
if ($LASTEXITCODE -ne 0) {
    throw '未安装 PyInstaller，请先执行：python -m pip install pyinstaller'
}

$BuildDir = Join-Path $Root 'build'
$OldOneDir = Join-Path $Root 'dist\Iperf3TestPlatform'
if (Test-Path $BuildDir) { Remove-Item $BuildDir -Recurse -Force }
if (Test-Path $OldOneDir) { Remove-Item $OldOneDir -Recurse -Force }

# 默认采用 --onefile 单文件封装，彻底消除外部散装 DLL 依赖
$pyiArgs = @(
    '-m', 'PyInstaller',
    '--noconfirm',
    '--clean',
    '--onefile',
    '--windowed',
    '--name', 'Iperf3TestPlatform',
    '--exclude-module', 'PyQt5',
    '--exclude-module', 'PyQt6'
)

# 自动将本机 iperf3.exe（及同目录可能存在的 cygwin1.dll）内嵌进单文件 .exe
if (-not $SkipBundleIperf3) {
    $iperfCmd = Get-Command iperf3 -ErrorAction SilentlyContinue
    if ($iperfCmd) {
        $iperfPath = $iperfCmd.Source
        $iperfDir = Split-Path -Parent $iperfPath
        $pyiArgs += @('--add-binary', "$iperfPath;.")
        $cygDll = Join-Path $iperfDir 'cygwin1.dll'
        if (Test-Path $cygDll) {
            $pyiArgs += @('--add-binary', "$cygDll;.")
        }
        Write-Host "已自动内嵌本机 iperf3 依赖：$iperfPath"
    } else {
        Write-Warning "本机未找到 iperf3.exe，生成的单文件 exe 将在运行时自动查找目标机 PATH 中的 iperf3"
    }
}

$pyiArgs += 'main.py'
& python @pyiArgs
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller 单文件构建失败 (exit=$LASTEXITCODE)"
}

Write-Host "独立单文件 Windows 程序已构建：$Root\dist\Iperf3TestPlatform.exe"
