<p align="center"><img src="assets/icon.png" width="96" alt="CapsWriter Online"></p>

# CapsWriter Online

> **按住 CapsLock 说话，松开就上屏。识别在云端，本机不跑任何模型。**

**CapsWriter Online** 是 [CapsWriter-Offline](https://github.com/HaujetZhao/CapsWriter-Offline) 的**纯在线**改造版：快捷键、热词、LLM 角色、托盘、日记这些体验原样保留，只把「音频 → 文字」这一段换成了云端识别——默认是阿里云百炼的 **Fun-ASR 实时识别**（也可换 Qwen-Audio 流式模型），Google **Gemini 3.5 Transcribe** 保留为可切换的第二选择。没有服务端，没有模型文件，一个 Python 进程搞定。

仅支持 Windows 10/11。

| 概览 | 额度 |
|---|---|
| ![概览](docs/images/overview.png) | ![额度](docs/images/usage.png) |
| **文件转录** | **设置** |
| ![文件转录](docs/images/files.png) | ![设置](docs/images/settings.png) |

> 截图里的数字是演示数据。

## ✨ 特性

- **图形界面**：概览（状态、最近识别）、额度（限额占用、用量与费用）、文件转录、设置（Key、识别选项）、日志，关窗口最小化到托盘；默认是 **WinUI 3（Windows 11 Fluent Design 2）** 风格（跟随系统深浅色，切换页面极快、无虚拟机卡顿），也可以在设置里一键切换为 **Material 3 Expressive**、经典的 Windows 原生控件 / 经典暗色，或 Sun Valley 现代风格。详见 [界面与额度说明](docs/gui-and-quota.md)。
- **两家识别服务，一键切换**：阿里云百炼（默认，Fun-ASR / Qwen-Audio）或 Google Gemini，设置里改完立即生效，两家的 Key 和用量互不影响。详见 [识别服务说明](docs/stt-providers.md)。
- **额度与用量**：阿里云显示免费额度剩余与限流状态，Gemini 显示近 60 秒请求数 / token 对照限额的仪表条；都有今日 / 本月 / 累计的次数、音频时长和估算费用、近 14 天柱状图、可选的月预算进度条。
- **语音输入**：按住 `CapsLock` 或鼠标侧键 `X2` 说话，松开即输入。默认去除末尾逗句号。
- **流式识别**：按下就连上云端（复用常驻连接），边说边传，松手后约 **0.5 秒**定稿；失败自动回退整段识别。
- **多语言**：自动判断语言，支持中英夹杂；也可指定语言。
- **smart 模式**（仅 Gemini）：去语气词、自我纠正、整理数字格式（可切 verbatim 原样转写）。
- **热词**：`hot.txt` 既作为云端热词表提示模型，又在本机做音素模糊匹配强制替换兜底。
- **正则替换**：`hot-rule.txt` 精准替换。
- **LLM 角色**：识别结果以角色名开头时转交该角色（润色、翻译、问答……），流式打字或 Toast 弹窗。
- **文件转录**：在界面「文件转录」页添加文件，或把音视频拖到 exe 上，生成 `.srt` 字幕、`.txt`、`.json`（词级时间戳）。长音频自动切块合并。
- **托盘菜单**：显示主窗口、打开日记、编辑热词、复制结果、清除 LLM 记忆、重开音频设备。
- **全部历史 / 录音保存**：「历史」页永久保存识别原文、处理后的文字和录音，可搜索、分页、打开录音；自动读取源码版和打包版已有的日记与录音。新录音默认用 24 kbps 单声道 Opus，编码失败保留 WAV，旧录音不重新编码。日志超过大小上限后完整 gzip 归档。

## 🎬 快速开始

### 方式一：直接用打包好的 exe（推荐）

1. 解压 `CapsWriter-Online` 文件夹，双击 `CapsWriter-Online.exe`。
2. Key：如果你的系统环境变量里已经有 `ALIYUN-APIKEY`（或 `DASHSCOPE_API_KEY`），什么都不用做，程序会自己读到；否则**首次启动会自动打开新手引导**——选识别服务（阿里云 / Gemini）→ 点引导里的链接直接到官网创建 Key → 粘贴进来保存，不用自己找地址。之后也能在「设置 → 新手引导…」重看，或点「设置 / 更换 Key…」更换（国际站和国内站的 Key 不通用，注意选对「地域」），再点「测试连接」。用 Gemini 时 Key 到 [AI Studio](https://aistudio.google.com/apikey) 创建。
3. 按住 `CapsLock` 说话，松开即上屏。要开机自启，在「设置」里勾选「开机自动启动」。

文件转录需要 [FFmpeg](docs/dependencies.md)（`winget install Gyan.FFmpeg`）。

### 方式二：从源码运行

1. **安装依赖**

   ```bat
   py -3.12 -m venv .venv
   .venv\Scripts\python -m pip install -r requirements.txt
   ```

   文件转录和录音压缩还需要 [FFmpeg](docs/dependencies.md)（`winget install Gyan.FFmpeg`）。

2. **配置 Key**：复制 `.env.example` 为 `.env`，填入 `ALIYUN-APIKEY=...`（阿里云百炼，默认）或 `GEMINI_API_KEY=...`（Google，到 [AI Studio](https://aistudio.google.com/apikey) 创建）；也可以直接用系统环境变量。

3. **启动**：双击 `start_client.bat` 打开界面（无黑窗口）；`start_console.bat` 是不开界面的控制台模式，日志直接打印，排查问题用；`run_silent.vbs` 启动后直接最小化到托盘。

4. **说话**：按住 `CapsLock`，说完松开。

命令行参数：`--minimized` 启动后最小化到托盘；`--no-gui` 控制台模式；`--quit` 通知正在运行的那一份退出；其余参数当作要转录的文件。同一时间只会运行一份，再次启动会唤起已有的窗口。

## ⚠️ 隐私与计费

- **你说的每一句话都会上传到所选的云端服务（阿里云百炼或 Google）。** 这是在线版和离线版最根本的区别。
- **阿里云**：按音频秒计费，估算单价默认 $0.00009/秒（约 $0.0054/分钟，**未能在官方页面核实**，以百炼控制台账单为准）；没有按请求数的每分钟限额，看账号的并发配额；免费额度请在控制台查看后填进「设置 → 额度」。数据如何被使用以阿里云的服务条款为准。
- **Google Gemini**：**免费层的数据可能被 Google 用于改进产品**，听写个人内容请在 AI Studio 绑定计费（Tier 1 起）。价格（Standard，以官方为准）：同步端点约 $0.005/分钟，Live 约 $0.009/分钟；实测 Tier 1 同步端点 **10 次/分钟**。遇到 429 会提示并保留录音。当前 Gemini 模型为**公开预览版**。
- 额度怎么看：两家都没有「按 Key 查询剩余额度」的接口，界面「额度」页是本程序自己的记账（只数字、不记识别内容），官方的用量、限额与账单以各自控制台为准（额度页有跳转按钮）。
- 模型 ID、限制、价格都可能变，所以放在 `config_client.py` 里而不是写进代码。

## 🔐 代码签名与隐私政策（Code Signing & Privacy Policy）

### 构建溯源与代码签名（Build Provenance & Code Signing）

- **官方构建与校验（阶段 1 — 当前已启用）**：所有公开发布包均由本仓库公开的 [GitHub Actions 工作流](.github/workflows/release.yml) 在隔离的 `windows-latest` 环境中直接从开源代码构建，并随 Release 附带 `SHA256SUMS.txt` 与 GitHub Artifact Attestations 构建溯源证明。下载后可通过以下命令验证文件完整性与来源：
  ```powershell
  # 1. 核对 SHA-256 校验和（与 Release 附件 SHA256SUMS.txt 比对）
  Get-FileHash .\CapsWriter-Online-<version>-win64.zip -Algorithm SHA256

  # 2. 使用 GitHub CLI 验证构建溯源证明（Artifact Attestations）
  gh attestation verify .\CapsWriter-Online-<version>-win64.zip --owner JiangChenXuZhen
  ```
- **代码签名政策（阶段 2 — SignPath Foundation 接入规划）**：本项目遵循开源代码签名透明规范，申请并通过审核后将启用 SignPath Foundation 免费开源代码签名：
  > Free code signing provided by [SignPath.io](https://signpath.io/), certificate by [SignPath Foundation](https://signpath.org/).
  - **角色分工**：Committers / Reviewers / Approvers 均由项目维护者 ZhenHua Qian（`JiangChenXuZhen`）负责；构建（`build`）与签名发布（`sign-and-release`）在 CI 中严格隔离为独立 Job，构建阶段不接触任何签名凭据。

### 隐私与系统权限边界（Privacy & Permissions）

- **本地键鼠与剪贴板权限**：程序在本地注册全局键鼠快捷键监听（`pynput`）仅用于响应用户设定的按住说话 / 单击录音热键，并在识别完成后将结果键入或粘贴到当前焦点输入框（受统一互斥锁保护、自动保留图片/文件等非文本剪贴板，并在终端窗口中跳过自动 `Ctrl+C` 读取选区）。程序绝不记录、存储或上传任何击键日志。
- **网络与数据流向**：程序**不包含任何开发者自建服务端、广告 SDK、崩溃上报或行为遥测**。语音音频与可选的 LLM 润色文本仅直接发送至用户自行选择并填入自有 API Key 的第三方端点（阿里云百炼、Google Gemini 或用户在 `LLM/*.py` 中显式配置的模型服务）。
- **本地存储**：所有识别历史、音频归档、用量计数和日志均保存在程序目录（`history/`、`20xx/`、`usage/`、`logs/`）及当前用户的 `.env` / `user_settings.json` 中，且日志对 API Key 实施全局自动脱敏。

### 完整卸载与数据清理（Uninstall & Data Removal）

1. 如曾开启「开机自动启动」，先在「设置」页取消勾选该项（或手动删除注册表 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` 下的 `CapsWriterOnline` 键值）。
2. 右键系统托盘图标选择「退出」（或运行 `CapsWriter-Online.exe --quit`）确保程序完全关闭。
3. 直接删除解压/安装目录（包含其中的 `history/`、`20xx/`、`usage/`、`logs/`、`.env`、`user_settings.json` 等全部本地数据）。
4. 如存在单实例运行缓存目录 `%LOCALAPPDATA%\CapsWriter-Online\`，一并删除即可彻底清理，不残留任何后台服务或驱动。

## ⚙️ 配置

所有设置都在根目录的 `config_client.py`；界面「设置」页里改的项保存在 `user_settings.json`（只存与默认值不同的项，删掉它即恢复默认）。常用项：

| 配置 | 默认 | 说明 |
|---|---|---|
| `stt_provider` | `'aliyun'` | `'aliyun'` 阿里云百炼 / `'gemini'` Google，见 [识别服务说明](docs/stt-providers.md) |
| `aliyun_model` | `'fun-asr-realtime'` | 阿里云模型 ID，也可填 `qwen-audio-3.1-asr-flash-streaming` |
| `aliyun_region` | `'sg'` | `'sg'` 新加坡（国际站）/ `'cn'` 北京（国内站），两地 Key 不通用 |
| `stt_backend` | `'live'` | `'live'` 流式（延迟低）/ `'sync'` 松手后整段上传 |
| `language` | `'auto'` | `'auto'` / `'chinese'` / `'english'` …… 或 BCP-47 列表，见 [识别语言](docs/languages.md) |
| `transcribe_mode` | `'smart'` | 仅 Gemini：`'smart'` / `'verbatim'`（文件转录出字幕时强制 verbatim） |
| `vocab_max_terms` | `100` | 从 `hot.txt` 取多少条作为云端词表 |
| `max_record_seconds` | `540` | 单次按住最长秒数（Gemini Live 单会话上限 10 分钟） |
| `shortcuts` | CapsLock / X2 | 快捷键，见文件内说明 |
| `file_seg_duration` | `1200` | 文件转录每块秒数（Gemini 词级时间戳单次上限 30 分钟） |

更多说明：

- [热词功能如何使用](docs/hotwords.md)
- [角色功能如何使用](docs/llm-roles.md)
- [识别服务说明（阿里云 / Gemini）](docs/stt-providers.md)
- [识别语言如何配置](docs/languages.md)
- [文件转录功能如何使用](docs/file-transcription.md)
- [常见问题](docs/faq.md)
- [更新日志](docs/CHANGELOG.md)

## 🧱 架构

```
快捷键 ─▶ 录音 (sounddevice 48k) ─▶ FIR 低通降采样 16k/int16
                                      │
              ┌───────────────────────┴───────────────────────┐
              ▼                                               ▼
   流式（边说边推）                              整段（松手后一次灌入）
   AliyunBackend.open_live（常驻 WebSocket）      AliyunBackend.transcribe（同一协议突发上传）
   或 GeminiLiveBackend                            或 GeminiSyncBackend
              └──────────── 失败自动回退 ─────────────────────┘
                                      ▼
                           RecognitionMessage
                                      ▼
   ITN / 中英间距 → 热词 RAG → 去末尾标点 → 正则规则 → LLM 角色（可选）
                                      ▼
                         打字 / 粘贴 ─▶ 录音归档 + 日记
```

代码在 `core/client/stt/`：`options`（语言映射、互斥规则）、`aliyun`（阿里云实时识别、连接复用、热词表）、`gemini_sync`、`gemini_live`、`env`（Key 查找与日志脱敏）、`session`（流式→整段回退）、`manager`（按服务商建后端、预热保活）、`fake`（离线测试后端）。

界面在 `core/client/gui/`（tkinter + sv-ttk）：主线程跑界面，识别客户端跑在后台线程（`controller`），两边通过 `core/client/events.py` 的事件总线和 `UiBridge`（`bridge`）交互；用量记账在 `core/client/usage.py`。

## 🧪 测试

```bat
.venv\Scripts\python -m pytest              :: 离线单元测试，不联网
set RUN_INTEGRATION=1 && .venv\Scripts\python -m pytest tests\test_integration_aliyun.py -v   :: 阿里云联网集成测试（约 1 分钟音频，几乎不花钱）
set RUN_INTEGRATION=1 && .venv\Scripts\python -m pytest tests\test_integration.py -v           :: Gemini 联网集成测试
```

`scripts/smoke_sync.py` 和 `scripts/smoke_live.py` 是阶段 0 的实验脚本，可用来快速确认 Key 和模型可用。

## 📦 打包

```bat
cd src
.venv\Scripts\python -m pip install -r requirements-dev.txt
powershell -File scripts\build_exe.ps1
```

产物输出在同级的 `..\runtime\`：`CapsWriter-Online.exe`（无控制台窗口的图形程序）与 `_internal\`（Python 运行时、第三方依赖及已编译的 `core` 内核）。`LLM\`、`config_client.py`、`hot.txt`、`hot-rule.txt` 等配置文件放在 `runtime\` 下，打包后仍可直接编辑。重新打包不会改动你在 `runtime\` 里积累的数据（`.env`、`user_settings.json`、日记 `20xx\`、历史 `history\`、日志 `logs\`、用量 `usage\`、改过的 `hot.txt`），并会自动清理临时构建目录 `build\` 与 `dist_stage\`；若 exe 正在运行可加 `-StopRunning`。

## 🙏 致谢

本项目基于 [HaujetZhao/CapsWriter-Offline](https://github.com/HaujetZhao/CapsWriter-Offline)（见 `LICENSE`），热词 RAG、LLM 角色、快捷键、托盘等模块来自原项目。
