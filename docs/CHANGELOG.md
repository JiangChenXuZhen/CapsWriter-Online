# 更新日志

## v1.1.3

- **彻底修复剪贴板粘贴上屏失效与输入法/提权窗口丢字问题**：
  - Windows 下 `_send_paste_shortcut()` 改用 64 位安全 Win32 `SendInput`（40 字节 `_INPUT` 联合体）发送带扫描码（`MapVirtualKeyW`）的虚拟键码序列 `VK_CONTROL` + `VK_V`，彻底摆脱 `pynput` 字符 `'v'` 在中文输入法/CapsLock/编辑器下的误触发问题。
  - 写入剪贴板后通过 `GetClipboardSequenceNumber` 轮询校验写入落地（最长 100ms）并固定缓冲 40ms 后再发 `Ctrl+V`，消除与 SyncClipboard、Windows 剪贴板历史等工具的竞态。
  - 新增 Windows UIPI 前台管理员提权窗口检测（`is_foreground_elevated()`）：当目标窗口为管理员权限或 `SendInput` 发送受阻时，跳过恢复旧剪贴板、将识别结果安全保留在剪贴板并在原生悬浮条明确提示手动 `Ctrl+V`；同步加固模拟打字模式 `_type_text()` 的 UIPI 与异常兜底，不再静默丢字。

## v1.1.2

- **精调 WinUI 3 / PowerToys 原厂四层色阶与微高光控件**：
  - 确立完整四层视觉层次：`--bg`（浅 `#f3f3f3` / 深 `#202020`）→ 右侧圆角内容层 `--layer`（浅 `rgba(255,255,255,0.50)` / 深 `rgba(58,58,58,0.30)`，配合 `8px` 左上圆角与 `--layer-border` 极淡边线，去掉 `.nav-pane` 硬分割线）→ 透明叠层卡片 `--surface`（浅 `rgba(255,255,255,0.72)` / 深 `rgba(255,255,255,0.0512)`）→ 控件微高光描边（`--ctrl-bg` / `--ctrl-hover` / `--ctrl-pressed` / `--ctrl-border` / `--ctrl-border-edge`，深色顶边微高光 `rgba(255,255,255,0.095)`、浅色底边微阴影 `rgba(0,0,0,0.16)`，应用于按钮、下拉框与输入框）。
  - 同步优化 WinUI 3 文字层级（深色主字纯白 `#ffffff` / 次要 `#c8c8c8`；浅色主字 `#1a1a1a` / 次要 `#5c5c5c`），全部满足 WCAG AA 对比度，浮层下拉/弹窗/底部保存栏使用独立实底 `--flyout-bg` 防止透字；Material 3 Expressive 皮肤保持原样不变。

## v1.1.1

- **修复设置页滚轮无法滚动问题**：为 `.app-shell`（CSS Grid）补齐 `grid-template-rows: minmax(0, 1fr)` 与 `overflow: hidden`，为 `.main-stage` / `.page-scroll` 补齐 `min-height: 0` 与独立 `overflow-y: auto`，彻底消除视口溢出被外层裁切的问题；移除 `ui-web/src/main.tsx` 的全局非被动 `{ passive: false }` `wheel` 监听，改在 WebView2 宿主侧通过 `CoreWebView2.Settings.IsZoomControlEnabled = False` 禁用缩放，恢复 Chromium 合成器丝滑滚动。
- **重做原生 Win32 悬浮条视觉**：彻底移除生硬的左侧竖条与高饱和蓝描边，改用对称内边距 + 单个带柔和外光晕的抗锯齿矢量语义圆点（录音珊瑚红 / 识别中主题强调色 / 警告与错误语义色）+ 极淡中性微边框与双层柔和底投影。
- **应用图标随主题动态换色（任务栏 / 标题栏 / 系统托盘）**：新增 `core/client/gui/icon_theme.py` 纯 Pillow 矢量动态图标引擎（WinUI 3 为 Fluent 蓝 `#0078D4`、Material 3 为标志性薰衣草紫 `#6750A4`、Classic 为钴蓝 `#2563EB`），缓存于 `%LOCALAPPDATA%\CapsWriter-Online\icons\`；热切主题立即同步更新任务栏、标题栏（释放旧 `HICON` 零泄漏）及系统托盘图标；默认静态 `assets/icon.ico` / `icon.png` 同步为 WinUI 3 Fluent 蓝。
- **Release 自动说明补齐 SignPath 英文政策链接**：在 `.github/workflows/release.yml` 自动生成的 Release 正文中附带 `Code Signing Policy & Privacy` 链接、`gh attestation verify` 校验命令及完整卸载说明。

## v1.1.0

- **全新 WebView2 桌面界面（彻底移除 Tkinter）**：
  - 使用 `pywebview`（Windows 11 原生 Edge WebView2）+ `ui-web/`（React + TypeScript + Vite 离线静态构建）重构全部 6 个页面（概览、历史、额度、文件转录、设置、日志），全面采用 PowerToys 风格的可折叠左侧 `NavigationView` 与 `SettingsCard` / `SettingsExpander` 布局，一帧到位、原生高刷滚轮平滑滚动、自定义下拉菜单绝不误改选项。
  - 原生支持 **WinUI 3（Fluent 2，默认 `auto`）** 与 **Material 3 Expressive（`m3-auto` / `m3-light` / `m3-dark`）** 双设计语言，实时同步 Windows 系统深浅色、DWM 动态强调色（自动 WCAG AA 对比度钳制）、Win11 标题栏暗色融合与 Mica 材质，一键热切零闪烁。
  - 彻底删除全部旧版 Tkinter 主界面、Tk Toast 与 `sv-ttk` / `tkhtmlview` 依赖，打包时 `--exclude-module tkinter` 精简运行时。
- **原生 Win32 分层窗口「正在听…」悬浮条**：
  - 改用 64 位安全 ctypes Win32 API（`UpdateLayeredWindow` + `CreateDIBSection`）与 Pillow 2x 超采样抗锯齿绘制真透明圆角胶囊，运行在独立轻量消息泵线程（`WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT | WS_EX_TOPMOST`），绝不抢焦点、鼠标穿透、不进任务栏，实时跟随当前主题与 DWM 强调色。
- **无边框 WebView2 Markdown LLM Toast**：
  - 重构 `ToastMessageManager` 为零 Tkinter 的无边框置顶 WebView2 弹窗，支持流式 Markdown 渲染、严格 HTML 白名单防 XSS 清洗、一键复制、完成后倒计时自动关闭（鼠标悬停暂停）与关闭即时触发 `stop_callback` 中止生成，彻底消除跨线程 Tk 崩溃隐患。
- **构建与 CI 升级**：`scripts/build_exe.ps1` 与 `.github/workflows/release.yml` 集成 `ui-web` 自动构建与 `webview`/`pythonnet`/`clr_loader` 打包收集，离线 `pytest` 门禁无 Tk 抖动全量运行；同步修正 `README.md` 标题为 `Code Signing Policy & Privacy` 以满足 SignPath 审核规范。

## v1.0.2

- **下拉框防滚轮误改与页面滚动重构**：拦截 `TCombobox` 默认滚轮切换，未展开时鼠标悬停滚动绝不误改选项并平稳转发给外层 `ScrollPage`，下拉列表展开时列表自身正常滚轮且不带动背景页；移除 `ScrollPage` 易互踩的 `<Enter>/<Leave>` 全局 `unbind_all('<MouseWheel>')`，增加安全槽与像素步进，消除滚屏顶部残缺卡片边框感；同步修正 WinUI 3 与 Material 3 下拉框悬停重影及 `LabelFrame` 9 宫格内边距贴合度。
- **Windows 系统动态取色与悬浮条主题联动**：读取 `HKCU\Software\Microsoft\Windows\DWM\AccentColor`（ABGR→RGB）动态派生 WinUI 3 / M3 强调色与选中底色，按 WCAG AA（文字 ≥ 4.5、图形 ≥ 3.0 且 `on_select != field`）自动钳制并在失败时安全回退；改造「正在听…」`CaptionOverlay` 悬浮条彻底移除写死暗色，联动当前深浅色与强调色并在热切主题时即时刷新。
- **大幅消除吐字卡顿**：默认开启已加固的线程安全剪贴板粘贴上屏（`paste = True`，整段瞬出且自动保护图片/文件等非文本剪贴板）；模拟打字模式在 Windows 下升级为 64 位安全 `SendInput` 批量 `KEYEVENTF_UNICODE` 注入，失败或非 Windows 自动回退 `keyboard.write`。
- **接入阿里云百炼 `qwen-audio-4-asr-streaming`（2026-12-30 新发布）**：设置页下拉框新增该模型，实时听写自动显式发送 `intermediate_result_enabled: True` 支持边说边预览并安全忽略 `heartbeat: True` 心跳帧，同时按模型自动采用国际站估算单价 `$0.00005/秒`（兼容用户自定义 `aliyun_price_per_second`，免费额度 36,000 秒）。
- **文档润色**：重写 `README.md` 去除公文与套话，保留完整的构建校验、SignPath Foundation 签名声明与隐私边界说明。

## v1.0.1

- **修复 Windows 11 高 DPI 任务栏与标题栏图标模糊**：
  - 根因：`assets/icon.ico` 全帧采用 PNG 压缩且 `16×16` 排在首位，导致 Tk 8.6 `iconbitmap(default=...)` 退化为拉伸 `16×16` 帧，且窗口缺少按 DPI 设置的 `WM_SETICON`。
  - 升级 `scripts/make_icon.py`：`256px` 以下帧改写标准 32-bit BGRA DIB（含 1-bit AND mask），`256px` 保留 PNG 压缩，并重新生成 `assets/icon.ico` / `icon.png` / `icon_preview.png`。
  - 在 `core/client/gui/win32_utils.py` 新增 64 位安全的 `set_window_icons()` 与 `destroy_icon()`，按窗口 DPI（`GetDpiForWindow` / `GetSystemMetricsForDpi`）通过 `LoadImageW` + `WM_SETICON` 加载并设置高清 `ICON_BIG`（任务栏 / Alt-Tab）与 `ICON_SMALL`（标题栏）。
  - 升级 `MainWindow._set_icon()`（多分辨率 `iconphoto` 供子窗口继承 + Win32 高清图标，并在 `_reveal()` 后刷新防止被 Tk 覆写，于 `close()` 完整释放 `HICON` 杜绝句柄泄漏），并优化 `core/ui/tray.py::_create_icon()` 优先精确选取 64×64 帧、避免小图放大。

## v1.0.0

自本版本起，CapsWriter Online 启用独立语义化版本号 **`1.0.0`**（独立于上游 CapsWriter-Offline 的 2.x/3.x 版本序列），作为公开开源发布基线：

- **默认主题升级为 WinUI 3（Windows 11 Fluent Design 2）**：`gui_theme = 'auto'` 默认采用原生高性能 WinUI 3 浅/深色跟随系统主题（基于 `clam` + 预合成不透明 9 宫格，切页极快、无虚拟机卡顿，带 Win11 一体标题栏），同时完整保留 **Material 3 Expressive**（`m3-auto` / `m3-light` / `m3-dark`）、经典浅色/暗色与 Sun Valley 供设置页一键切换。
- **历史页「识别失败一键手动救回（重新 ASR）」**：支持对任意包含合法本地录音的历史记录一键后台直调当前 STT `sync` 后端重新识别，复用 ITN / 繁简 / 音素热词 / 正则后处理链路，原地更新记录并自动复制到剪贴板，内置防重复点击、数字静音二次确认与音频白名单校验，不产生 `.srt`/`.txt`/`.json` 散文件。
- **全量 P0 / P1 安全与稳定性加固（5 Critical + 14 High 清零）**：
  - 单实例命名管道移除 `pickle` 改用 JSON + 会话随机令牌，LLM 角色脚本改用安全 AST 解析替代动态 `__import__`，UDP 控制新增 HMAC-SHA256 鉴权、防重放与 Windows `SO_EXCLUSIVEADDRUSE`；
  - 音频支持多采样率协商、任意常见采样率至 16k 流式抗混叠重采样、溢出限频告警与蓝牙友好按需开麦开关，PortAudio 异常断流改为后台防抖退避恢复；
  - Win32 低级键鼠钩子非阻塞 FIFO 卸载、全锁键恢复与单击模式状态机修复，剪贴板统一互斥锁与 Win32 多格式无损恢复、终端窗口跳过自动 `Ctrl+C`；
  - SQLite 共享单例 + WAL + 分批导入与历史页后台异步刷新，云端保活指数退避与鉴权失败暂停，LLM 全局日志脱敏、合理超时与取消修复，64 位安全 Win32 `HWND`/`HRGN` 封装与 `pystray` 线程安全加固。
- **开源发布与供应链透明（MIT）**：支持 GitHub Actions Build/Sign 双 Job 隔离构建、离线 `pytest` 门禁、Windows PE 版本元信息嵌入、`SHA256SUMS.txt` 与 GitHub Artifact Attestations（SLSA v1）构建溯源验证。

## 2026-11-05

- **界面换成 Material 3 Expressive，并作为默认**（`gui_theme = 'auto'` 现在是 M3、跟随系统深浅色；另有 `m3-light` / `m3-dark` 固定深浅）：M3 基线色板（主色和图标一致），胶囊按钮按下时圆角收紧，标签页用胶囊指示器，输入框 / 下拉框 / 列表 / 卡片 / 分组框改成大圆角，滚动条是没有箭头的细胶囊，仪表条是带间隙和终点圆点的 M3 进度条，Win11 上标题栏染成页面底色。浅 / 深各是一个以 clam 为父的 ttk 主题，图元素第一次进入时按 DPI 画好，之后切换只是换主题，速度同原生控件；没装 PIL 时退回经典风格。原来的浅色 / 暗色改名「经典浅色 / 经典暗色」，仍可在设置里选。
- M3 两套配色的文字、输入框边、图形对比度有测试把关；`scripts/gui_screenshots.py` 新增 `m3` / `m3-dark` 截图模式。

## 2026-11-03

- 复核与打磨：文字原文在后处理前先保存；压缩完整解码、校验时长后才清理本次中间 WAV，出字不等待压缩校验。输入或归档异常不会堵住下一条识别。
- 修复无录音历史重新导入时重复、索引暂时不可写导致日记也失败的问题；新日记保留任务标记、原始识别和最终输出，可单独重建历史。
- 备份恢复到新目录时自动更新内部录音路径；修复 LLM 日记中的录音链接。
- 修复已创建的下拉列表没有随主题变色、文件选择框相对路径解析错误；设置页长说明自动换行，下拉字段完整展开。

- 新增永久历史页：搜索、分页、查看原始识别与最终输出、打开录音；只读导入源码版和打包版的旧日记与录音，不限制保存条数。
- 文字历史不再依赖录音保存开关；识别失败、静音和空结果也写入归档。输出或 LLM 失败前先保存识别记录。
- 新录音默认使用 24 kbps 单声道 Opus；先落盘 WAV，编码失败保留原始 WAV，同秒同名录音不会覆盖。旧录音不转码。
- 日志达到上限后完整 gzip 归档；新增无损历史备份脚本，备份附带 SHA-256 清单。
- 重置用量统计前完整压缩归档旧记录，避免丢失历史用量。
- 补齐消息框、文件选择框的暗色主题；设置风格可立即切换，已有页面、自绘图形与文字同步更新；窗口构建期间保持隐藏，避免白底闪现。

## v3.2-online（换用阿里云百炼识别）

- **新增识别服务：阿里云百炼，并作为默认**（`stt_provider = 'aliyun'`）。默认模型 `fun-asr-realtime`（Fun-ASR 实时识别，走 WebSocket），也可以在设置里换成 `qwen-audio-3.1-asr-flash-streaming`（阿里新一代，数字和术语更准、略慢），同一套代码。Gemini 仍然保留，在「设置 → 识别服务」里一键切换，立即生效。详见 [识别服务说明](stt-providers.md)
- **松手到出字约 0.5 秒**：按键时复用常驻的空闲 WebSocket 连接（省掉 1.4~2.2 秒建连），预热每 30 秒检查连接；复用的连接已失效时自动换新连接重试；流式 2 秒内没出结果仍会并发整段识别、谁先到用谁
- **整段识别 / 文件转录走同一个实时协议突发上传**（实测 3 分钟音频 1.3 秒发完、整体约 11 倍速出结果），不走要排队的「上传 OSS + 异步任务」；21 分钟的文件约 2 分钟转完；返回词级时间戳，字幕、热词可同时使用（Gemini 里二者互斥）
- **热词表**：`hot.txt` 自动同步成阿里云热词表（`vocabulary_id`），改动后更新同一张表（每个账号最多 10 张），ID 缓存在 `aliyun_vocab.json`
- **Key 读取**：`ALIYUN-APIKEY`（也认 `DASHSCOPE_API_KEY`）→ `.env` → 注册表里的用户 / 系统环境变量（刚在系统设置里添加、进程还没拿到时也能读到）；界面里填的 Key 写进 `.env` 的 `ALIYUN-APIKEY`
- **额度页按服务商切换**：阿里云显示「免费额度剩余 + 限流状态」（按音频秒计费，没有每分钟请求数 / token 限额），Gemini 仍显示速率限制仪表条；两家的用量分开记账（`usage\*.jsonl` 里阿里云的行带 `"p":"a"`），「清空统计」只清当前服务商
- **设置页**：识别服务、模型（下拉可填）、地域；切换服务后「设置 / 更换 Key」按选中的服务写对应的变量；地域不匹配、模型 ID 不存在、欠费等给出中文提示
- **打包脚本不再覆盖用户数据**：先打到 `dist_stage\`，再同步到 `dist\`，保留 `.env`、`user_settings.json`、日记 `20xx\`、`logs\`、`usage\` 和改过的 `hot.txt`；`config_client.py` 与已有的不同会先留 `.bak`；`-StopRunning` 可按完整路径关掉正在运行的 exe
- **新图标（Material 3 风格）**：M3 基线主色的圆角方块 + 左边一个话筒、右边三行"文字"（左边说、右边出字，表示语音转写），整组图形左右、上下都居中，不再沿用旧版的黑底红字 Cw；`.ico` 含 16~256 共 10 个尺寸，每个尺寸单独按矢量重画（小尺寸加粗笔画、减少文字行数）；由 `scripts/make_icon.py` 生成，窗口、托盘（录音时右下角带红点）、exe 文件图标都用它
- **暗色界面，并默认跟随系统**（`gui_theme = 'auto'`）：Windows 的应用模式是深色就用暗色，否则仍是原来的浅色；也可以在设置里固定选「浅色 / 暗色」。暗色用 ttk 的 clam 主题 + 自己配的深色样式（不用位图，和原生控件一样快），连标题栏也变暗；复选框按屏幕 DPI 重画（clam 自带的固定 10 像素，高分屏上看不清）；次要文字改用对比度够的浅灰，所有文字 / 图形颜色的对比度有测试把关。系统弹出的消息框和文件选择框仍是系统自己的浅色。改完风格需要重启
- 修复：窗口创建 `ttk.Style` 时没指定窗口，同时有多个 Tk 窗口时样式会配到别的窗口上（只影响测试，程序里只有一个窗口）
- 修复：流式会话在「等 task-started」时被取消（短按）不会再被误当成连接失效而继续跑

## v3.1-online（图形界面）

- **图形界面**：概览 / 额度 / 文件转录 / 设置 / 日志五个页面，托盘常驻，高分屏下字体与控件统一缩放；中文长句可在任意字间换行。默认用 Windows 原生控件（实测在虚拟机里切页 30~150 ms，Sun Valley 要 300~2000 ms），设置里可换成 Sun Valley 现代风格（跟随系统深浅色，需重启）
- **Toast 与界面共用一个 Tk**：同一进程里两个线程各跑一个 Tk 会让 Toast 报「main thread is not in main loop」弹不出来，现在 Toast 复用界面的根窗口
- **额度与用量**：近 60 秒请求数与输入 token 对照限额的仪表条、429 退避倒计时、今日 / 本月 / 累计统计与估算费用、近 14 天音频时长柱状图、每月预算进度条；记录追加写入 `usage\*.jsonl`，只含数字
- **打包成 exe**：`CapsWriter-Online.exe` 无控制台窗口；`core\`、`config_client.py`、`hot.txt` 等仍是可编辑的散文件；`--minimized` / `--no-gui` / `--quit` 命令行参数
- **单实例**：重复启动会唤起已有窗口 / 把文件交给它转录（命名管道，第二份几乎立刻退出）
- **界面里设置 API Key**：写入 `.env` 并立即生效，`.env` 里的非空值优先于系统环境变量；新增 `user_settings.json` 保存界面里改的设置
- **录音时的屏幕提示**：按住说话时屏幕下方出现「● 正在听…」小条（不抢焦点、鼠标穿透、短按不闪），可选边说边显示 Live 的实时字幕；托盘图标录音时带红点，概览页有麦克风电平条
- **快捷键可在界面里改**：勾选 CapsLock / 鼠标侧键 / 另加一个键盘键，保存后立即重建监听
- **静音保护**：录到数字静音（麦克风被静音 / 被隐私设置拦截）时不再发云端请求，直接提示检查麦克风；找不到麦克风时不再退出，可「重开音频设备」
- **启动更快**：界面不再等客户端的重依赖加载完才出现（窗口约 1~2 秒出现，录音 / 快捷键在后台加载）
- **与旧版同时运行的提示**：检测到旧的离线版 `start_client.exe` 也在运行（会重复响应同一个快捷键、文字上屏两遍）时，概览页状态卡片里给出警告
- **开机自启**：设置页一键开关
- **健壮性**：控制台是 GBK 时打印音频设备名里的 ® 不再让启动崩溃；ffmpeg 子进程不再弹黑窗
- 同步识别返回的真实 token 数、文件转录的分块进度通过事件总线（`core/client/events.py`）发布，界面按需订阅

## v3.0-online（纯在线版）

基于 CapsWriter-Offline v2.6 改造，识别全部走云端 **Gemini 3.5 Transcribe**，本机不再加载任何识别模型，也不再有服务端。

- **云端识别**：麦克风默认用 Live 流式端点（`gemini-3.5-transcribe-live`），按住说话期间边说边传，松手后约 0.5 秒定稿；Live 失败自动回退整段识别（`gemini-3.5-transcribe`）
- **单进程客户端**：删除 `core/server/`、`config_server.py`、`models/`、WebSocket 通信；热词、LLM 角色、快捷键、托盘、日记等模块原样保留
- **热词即词表**：`hot.txt` 的主词同时作为云端 custom_vocabulary，客户端音素替换继续兜底
- **smart / verbatim**：麦克风默认 smart（去语气词、整理数字）；文件转录强制 verbatim + 词级时间戳
- **文件转录**：长音频自动按约 20 分钟切块（切点落在静音处）、块间重叠去重合并；词级时间戳模式返回的繁体字自动转回简体
- **错误处理**：断网、429、5xx、Key 无效、超时均给出中文提示；识别失败时录音一定保留，文件名标 `[识别失败]`
- **录音降采样**：48k→16k 改用带状态的 FIR 低通抽取，不再直接抽样（避免混叠）
- **阶段耗时**：`press → first_audio → release → request_sent → first_byte → final → typed`
- **移除**：CT-Transformer 补标点、Fun-ASR 专用的「上下文」、GPU 加速/保活、`hot-server.txt`
- **安全**：不再把 API Key 写进代码；角色文件改读环境变量 / `.env`

## v2.6

- **GPU 预加速**：服务端新配置（默认关闭），适用于 Nvidia 独显，录音开始时主动锁定显存高频率，大幅降低模型转录延迟至 0.1s
- **标点处理优化**：仅对 8 词以内的结果去除末尾标点，长句不再误伤；可通过配置 config_client.py 指定某些程序强制去除标点
- **带延迟的附加回车**：用于同花顺等场景，输入股票名后等待 0.5s 自动回车切换，可在 config_client.py 配置
- **角色功能简化**：角色功能简化为单一开关；默认角色改用 DeepSeek API，方便新用户填入密钥后直接体验
- **ITN 增强**：连续多数字转换更鲁棒
- **活动窗口日志**：每次识别后通过 debug 日志输出当前活动窗口名，方便用户配置 paste_apps
- **标点模型容错**：取消强制检查，加载失败时静默回退，避免启动受阻
- **热词使用体验**：右键菜单点击「热词」直接打开 hot.txt 文件，不再弹窗
- **重启菜单**：托盘右键新增「重启」选项，便于修改配置后快速重启生效
- **集成显卡兼容**：加入调试性配置项，集显出问题时可通过禁用 feature 解决
- **Windows Terminal 适配**：支持隐藏 Windows Terminal 控制台窗口

## v2.5

- **引入 [Qwen3-ASR-1.7B](https://github.com/HaujetZhao/Qwen3-ASR-GGUF)**：140ms 极速推理，准确率夯爆。Decoder Vulkan 加速默认打开，需占 1.6GB 显存。显卡空闲时，会降低显存频率，冷启动转录延迟升至 300ms。若用管理员权限运行 `nvidia-smi -lmc 9000` 锁定显存不降频，实测 RTX5050 转录延迟可降至 100ms
- **集成 Force Aligner**：辅助 Qwen3-ASR 支持时间戳，按需加载、超时释放，仅文件转录时占用资源
- **热词别名**：热词支持用 `|` 分隔定义多个别名，
- **角色别名**：`name` 用 `|` 分隔定义多个别名，解决 ASR 对角色名识别不准的问题
- **移除纠错历史**：热词别名已能覆盖纠错历史的需求，移除 `hot-rectify.txt` 及相关逻辑
- **文件转录支持热词**：文件转录现在也可以使用热词功能
- **语言配置**：`config_client.py` 新增 `language` 选项，支持指定识别目标语言
- **架构重构**：进行了大量重构，方便后续维护
- **日志优化**：只保留一份日志文件

## v2.4

- **改进 [Fun-ASR-Nano-GGUF](https://github.com/HaujetZhao/Fun-ASR-GGUF) 模型，使 Encoder 支持通过 DML 用显卡（独显、集显均可）加速推理，Encoder 和 CTC 默认改为 FP16 精度，以便更好利用显卡算力**，短音频延迟最低可降至 200ms 以内。
  - 若用管理员权限运行 `nvidia-smi -lmc 9000` 锁定显存不降频，实测 RTX5050 转录延迟可降至 100ms
- 服务端 Fun-ASR-Nano 使用单独的热词文件 hot-server.txt ，只具备建议替换性，而客户端的热词具有强制替换性，二者不再混用
- 可以在句子的开头或结尾说「逗号、句号、回车」，自动转换为对应标点符号，支持说连续多个回车。
- Fun-ASR-Nano 加入采样温度，避免极端情况下的因贪婪采样导致的无限复读
- 服务端字母拼写合并处理

## v2.3

- **引入 [Fun-ASR-Nano-GGUF](https://github.com/HaujetZhao/Fun-ASR-GGUF) 模型支持，推理更轻快**
- 重构了大文件转录逻辑，采用异步流式处理
- 优化中英混排空格
- 增强了服务端对异常断连的清理逻辑

## v2.2

- **改进热词检索**：将每个热词的前两个音素作为索引进行匹配，而非只用首音素索引。
- **UDP广播和控制**：支持将结果 UDP 广播，也可以通过 UDP 控制客户端，便于做扩展。
- **Toast窗口编辑**：支持对角色输出的 Toast 窗口内容进行编辑。
- **多快捷键**：支持设置多个听写键，以及鼠标快捷键，通过 pynput 实现。
- **繁体转换**：支持输出繁体中文，通过 zhconv 实现。

## v2.1

- **更强的模型**：内置多种模型可选，速度与准确率大幅提升。
- **更准的 ITN**：重新编写了数字 ITN 逻辑，日期、分数、大写转换更智能。
- **RAG 检索增强**：热词识别不再死板，支持音素级的 fuzzy 匹配，就算发音稍有偏差也能认出。
- **LLM 角色系统**：集成大模型，支持润色、翻译、写作等多种自定义角色。
- **纠错检索**：可记录纠错历史，辅助LLM润色。
- **托盘化运行**：新增托盘图标，可以完全隐藏前台窗口。
- **完善的日志**：全链路日志记录，排查问题不再抓瞎。


## v1.0 

- 通过分段识别和去重，实现了支持无限时长语音的转写
- 客户端支持转写音视频文件为 srt 字幕，只需将音视频文件拖动到客户端 exe 上打开即可

## v0.6 


- 新增日记功能，将每日的录音结果保存在一个 Markdown 文件中
- 新增关键词日记功能，每日的以关键词开头的录音结果会保存在特别的 Markdown 文件中
- 新建录音文件夹的时候，会复制一个 Python 辅助脚本，用于清理没有被 Markdown 文件引用的附件，这样一来，通过编辑 Markdown 日记就可以清理不需要保存的录音
- 新增定义录音文件保存目录
- 默认保存48000采样率高品质录音录音，如果用户安装了 FFmpeg 则保存为 mp3 格式，否则保存为 wav 格式
- 输入方式改为模拟 Ctrl + V 粘贴，粘贴完后恢复剪贴板内容
- 使用 rich 库输出彩色文字，尽量在各种终端达到一致的显示效果

## v0.5 

- 修改热词文件后，不用重启客户端，就可以动态更新热词了。

## v0.4

- 为客户端加入了三种热词功能：中文、英文、自定义
- 改进了对中文数字的搜索，当数字的左侧或者右侧有英文时，就一定会被选中。
- 改进了中英空格排版，能够正常输出 iPhone 4s 这样的词语。


## v0.3 

- 客户端当音频设备名不可 utf-8 解码时，不再闪退
- 客户端添加配置可以编辑修改，要消除识别结果末尾哪些标点
- 客户端添加配置可以修改快捷键
- 客户端添加配置可以修改快捷键触发的时间阈值
- 客户端连接中断会自动进行重试
- 客户端提示当前所用的快捷键
- 服务端对识别结果，中英文混排进行空格校正
- 当地址无法被绑定时提示问题，而不是直接闪退


## 起源

**2020年10月**，因手机上的语音输入法很好用，但电脑上却没有足够好用的语音输入法，我手写了一个工具 **[CapsWriter](https://github.com/HaujetZhao/CapsWriter)**，通过长按大写锁定键录音，松开后，调用阿里云的一句话识别 API，识别后上屏。12月的时候，还加入图形化界面。但当时大学宿舍的校园网经常抽风，没有稳定的网络环境，转录延迟飘忽不定。有时候说完话了，等了好几秒，才发现 WiFi 没有连接，毁心态。但是当时并没有识别率能满足要求的离线中文 ASR 模型。

后来 Whisper 发布，中文识别率确实不错，但是模型延迟很高，无法满足本地语音输入。

到了**2023年5月**，在B站看到了 [极客湾](https://space.bilibili.com/25876945) 的视频 [我们做了个能对话的AI派蒙，免费给大家玩！](https://www.bilibili.com/video/BV1bm4y117ba/) ，他们实现的效果非常好，其中提到 ASR 模型用了阿里 [FunASR](https://github.com/modelscope/FunASR) 团队发布的开源 [Paraformer](https://www.modelscope.cn/models/iic/speech_paraformer-large_asr_nat-zh-cn-16k-common-vocab8358-tensorflow1) 模型，于是就拿来测试了下，果然识别准确率很棒、延迟超低，于是弃坑 **[CapsWriter](https://github.com/HaujetZhao/CapsWriter)** ，立马新开了 **[CapsWriter-Offline](https://github.com/HaujetZhao/CapsWriter-Offline)** ，用 [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) 调用 Paraformer 进行转录，效果非常好。

**2025年12月09日**，我看到阿里 [FunASR](https://github.com/modelscope/FunASR) 团队开源了 [Fun-ASR-Nano](https://www.modelscope.cn/models/FunAudioLLM/Fun-ASR-Nano-2512) 模型，拿来一测，果然准确率又上一个台阶，在 sherpa_onnx 支持后，我赶紧更新了 CapsWriter-Offline v2.1，一次性加入了 SenseVoice-Small 和 Fun-ASR-Nano 模型的支持。但问题是当时 sherpa_onnx 是用 ONNX 实现的 Fun-ASR-Nano，速度有些慢。

我研究了 Fun-ASR-Nano 的架构，发现它的 Decoder 是 LLM 架构，而推理 LLM 最快的是 [LLama.cpp](https://github.com/ggml-org/llama.cpp) 。虽然我编程能力差，但刚好此时，Google 推出了 Antigravity AI 编程 IDE，里面有 Gemini 和 Claude 模型，在他们的帮助下，我成功写出了 [Fun-ASR-GGUF](https://github.com/HaujetZhao/Fun-ASR-GGUF)，用 onnx 和 gguf 格式混合运行 Fun-ASR-Nano，用 [LLama.cpp](https://github.com/ggml-org/llama.cpp) 加速它的 LLM Decoder 部分，在我的笔记本上实现了最快的推理速度：

| 设备 | RTF |
|------|-----|
| GPU RTX5050  | 0.025 |
| CPU U9-285H  | 0.1 |

**2026年01月21日**，[Qwen3-TTS](https://www.modelscope.cn/collections/Qwen/Qwen3-TTS) 开源发布了，生成效果极其优异，让我特别想要，但官方版本推理速度很慢，于是基于 [Fun-ASR-GGUF](https://github.com/HaujetZhao/Fun-ASR-GGUF) 的加速推理经验，在 Antigravity 的帮助下，我又实现了 [Qwen3-TTS-GGUF](https://github.com/HaujetZhao/Qwen3-TTS-GGUF) ，也是用 [LLama.cpp](https://github.com/ggml-org/llama.cpp) 加速它的 LLM Decoder 部分。

**2026年01月28日**，间隔没几天，[Qwen3-ASR](https://www.modelscope.cn/collections/Qwen/Qwen3-ASR) 开源发布了，本来没抱太大预期的，但下载 1.7B 一测后，又给我震惊了，准确率竟比 Fun-ASR-Nano 还上一个台阶，能吊打闭源模型！于是在 [Qwen3-TTS-GGUF](https://github.com/HaujetZhao/Qwen3-TTS-GGUF) 经验的帮助下，我马不停蹄地实现了 [Qwen3-ASR-GGUF](https://github.com/HaujetZhao/Qwen3-ASR-GGUF) 加速推理，实现了最快的推理速度：

| 设备 | RTF |
|------|-----|
| GPU RTX5050  | 0.05 |
| CPU U9-285H  | 0.2 |

这就是 CapsWriter-Offline 大致的来路。总体就是这几个组件：

- 模型推理
- 热词替换
- 按键监听与录音

当前只有 Windows 的打包，是因为我只有 Windows 电脑，没有 Linux 与 MacOS 的需求。在 Vibe Coding 时代，我相信需求的小伙伴在 Claude Code 的帮助下，也能在其系统上做出类似功能的实现。
