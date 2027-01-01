# 用 PyInstaller 打包 CapsWriter Online（onedir，无控制台窗口的图形界面程序）
#   powershell -File scripts\build_exe.ps1
#
# 目录结构：
#   src\       —— 源码工程、测试、构建脚本与虚拟环境
#   runtime\   —— 打包后的运行时目录：
#     CapsWriter-Online.exe + _internal\   （Python 运行时、第三方依赖与编译后的 core 内核）
#     LLM\ config_client.py hot.txt hot-rule.txt assets\ .env.example
#                                          （用户可直接编辑的配置、角色与热词）
#     20xx\ history\ logs\ usage\ .env user_settings.json
#                                          （运行时数据，重新打包时完整保留）
#
# 参数：
#   -ConfigOnly    不重新编译 exe，只把 LLM\、config_client.py、图标等散文件同步到 runtime
#   -SyncStage     不重新编译，把上次留在 dist_stage\ 里的产物同步到 runtime
#   -StopRunning   runtime 里的 exe 正在运行时先将它关闭；不加则报错退出
#   -KeepStage     打包同步完成后保留 build\ 和 dist_stage\ 临时目录（默认自动清理）
param(
    [Alias('LooseOnly')][switch]$ConfigOnly,
    [switch]$SyncStage,
    [switch]$StopRunning,
    [switch]$KeepStage
)

$ErrorActionPreference = 'Stop'
$srcRoot = Split-Path -Parent $PSScriptRoot
Set-Location $srcRoot

$py = Join-Path $srcRoot '.venv\Scripts\python.exe'
if (-not (Test-Path $py)) {
    $parentVenv = Join-Path (Split-Path -Parent $srcRoot) '.venv\Scripts\python.exe'
    if (Test-Path $parentVenv) { $py = $parentVenv }
    else { throw '请先在 src\.venv 创建虚拟环境并安装 requirements-dev.txt' }
}

$name = 'CapsWriter-Online'
$stage = Join-Path $srcRoot "dist_stage\$name"
$repoRoot = Split-Path -Parent $srcRoot
if ((Split-Path -Leaf $srcRoot) -eq 'src') {
    $dst = Join-Path $repoRoot 'runtime'
} else {
    $dst = Join-Path $srcRoot 'runtime'
}

if (-not ($ConfigOnly -or $SyncStage)) {
    # 1) 扫描源码（core/ LLM/ config_client.py）里 import 的全部标准库 + 第三方模块
    $hidden = @(& $py scripts\list_imports.py | Where-Object { $_ })
    # 2) 运行时动态加载的后端 / 平台实现
    $hidden += @(
        'logging.handlers', 'h2', 'hpack', 'hyperframe', 'websockets', 'websockets.asyncio.client', 'websockets.protocol',
        'dotenv', 'sv_ttk',
        'tkinter', 'tkinter.ttk', 'tkinter.filedialog', 'tkinter.messagebox', 'tkinter.simpledialog',
        'multiprocessing.connection', 'winreg',
        'pynput.keyboard._win32', 'pynput.mouse._win32', 'pystray._win32',
        'PIL.ImageTk', 'PIL.ImageGrab', 'win32api', 'win32con', 'win32clipboard', 'pywintypes',
        'google.genai.live'
    )
    $hidden = $hidden | Sort-Object -Unique

    if (Test-Path 'dist_stage') { Remove-Item -LiteralPath 'dist_stage' -Recurse -Force }
    New-Item -ItemType Directory -Force 'build' | Out-Null
    # 使用绝对路径：--specpath build 会让 PyInstaller 相对 build\ 解析相对路径
    $versionInfoPath = Join-Path $srcRoot 'build\version_info.txt'
    & $py -B scripts\gen_version_info.py --output $versionInfoPath
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $versionInfoPath)) {
        throw "生成 Windows 版本信息失败（退出码 $LASTEXITCODE）"
    }

    $piArgs = @(
        'start_client.py', '--name', $name, '--noconfirm', '--clean', '--windowed',
        '--distpath', 'dist_stage', '--workpath', 'build', '--specpath', 'build',
        '--icon', (Resolve-Path 'assets\icon.ico').Path,
        '--version-file', $versionInfoPath,
        '--collect-submodules', 'core', '--collect-data', 'core',
        '--exclude-module', 'core.client.hotword.hotword_standalone',
        '--exclude-module', 'core.client.hotword.hotword_generate_nb',
        '--exclude-module', 'google.genai.tests', '--exclude-module', 'pytest',
        '--exclude-module', 'config_client', '--exclude-module', 'LLM',
        '--collect-data', 'pypinyin', '--collect-data', 'sv_ttk',
        '--collect-all', 'google.genai', '--collect-all', 'tkhtmlview'
    )
    foreach ($m in $hidden) { $piArgs += @('--hidden-import', $m) }

    $ErrorActionPreference = 'Continue'
    & $py -m PyInstaller @piArgs 2>&1 | ForEach-Object { "$_" }
    $code = $LASTEXITCODE
    $ErrorActionPreference = 'Stop'
    if ($code -ne 0) { throw "PyInstaller 失败（退出码 $code）" }
    if (-not (Test-Path "$stage\$name.exe")) { throw "没有生成 $stage\$name.exe" }
}
if (-not $ConfigOnly -and -not (Test-Path "$stage\$name.exe")) {
    throw "没有 $stage\$name.exe，请先不带 -SyncStage 打包一次"
}

$exe = Join-Path $dst "$name.exe"

# 检查 runtime 里的 exe 是否正在运行
$running = @(Get-Process -Name $name -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe })
if ($running.Count -gt 0) {
    if (-not $StopRunning) { throw "$exe 正在运行（PID $($running.Id -join ', ')）。请先退出它（或加 -StopRunning）再打包同步。" }
    foreach ($p in $running) { Stop-Process -Id $p.Id -Force }
    Start-Sleep -Seconds 2
}

New-Item -ItemType Directory -Force $dst | Out-Null

# 清理旧版遗留在 runtime 下的散装 core 源码目录（现已编译进 _internal）
if (Test-Path "$dst\core") {
    Remove-Item -LiteralPath "$dst\core" -Recurse -Force
}

# 程序文件：exe + _internal 整体镜像
if (-not $ConfigOnly) {
    Copy-Item "$stage\$name.exe" $dst -Force
    & robocopy "$stage\_internal" "$dst\_internal" /MIR /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "同步 _internal 失败（robocopy 退出码 $LASTEXITCODE）" }
}

# 用户可编辑 LLM 角色脚本：仅在目标缺失时复制默认模板，绝不删除用户自建角色或覆盖已修改的角色
New-Item -ItemType Directory -Force "$dst\LLM" | Out-Null
Get-ChildItem 'LLM' -File | Where-Object { $_.Extension -eq '.py' } | ForEach-Object {
    $targetRole = Join-Path "$dst\LLM" $_.Name
    if (-not (Test-Path $targetRole)) {
        Copy-Item $_.FullName $targetRole
    }
}

New-Item -ItemType Directory -Force "$dst\assets" | Out-Null
foreach ($icon in 'icon.ico', 'icon.png') {
    if (Test-Path "assets\$icon") { Copy-Item "assets\$icon" "$dst\assets\$icon" -Force }
}
Copy-Item '.env.example' $dst -Force

# config_client.py：和已有的不同就先留一份 .bak
if ((Test-Path "$dst\config_client.py") -and ((Get-FileHash "$dst\config_client.py").Hash -ne (Get-FileHash 'config_client.py').Hash)) {
    Copy-Item "$dst\config_client.py" "$dst\config_client.py.bak" -Force
}
Copy-Item 'config_client.py' $dst -Force

# 热词文件是用户自己维护的：只在没有时才拷
foreach ($f in 'hot.txt', 'hot-rule.txt') {
    if (-not (Test-Path "$dst\$f")) { Copy-Item $f $dst }
}
Get-ChildItem $dst -Recurse -Directory -Filter __pycache__ -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force

# 默认清理临时构建目录，保持源码目录干净
if (-not $KeepStage -and -not $ConfigOnly) {
    foreach ($tmp in 'dist_stage', 'build') {
        if (Test-Path $tmp) { Remove-Item -LiteralPath $tmp -Recurse -Force }
    }
}

Write-Host "打包完成：$exe"
Write-Host '运行方式：直接双击 runtime\CapsWriter-Online.exe'
