<p align="center"><img src="assets/icon.png" width="96" alt="CapsWriter Online"></p>

# CapsWriter Online

> **按住 CapsLock 说话，松开上屏。语音识别走云端，本机不装也不跑任何本地模型。**

**CapsWriter Online** 是 [CapsWriter-Offline](https://github.com/HaujetZhao/CapsWriter-Offline) 的纯在线版本。原来的快捷键、热词、LLM 角色、托盘和日记习惯基本照旧，只把本地识别换成了云端接口——默认走阿里云百炼（`fun-asr-realtime`，也支持 2026-12-30 新发布的 `qwen-audio-4-asr-streaming` 和 `qwen-audio-3.1-asr-flash-streaming`），Google **Gemini 3.5 Transcribe** 留作备选。不需要单独起服务端，也不用下几百兆模型，单进程直接跑。

目前仅支持 Windows 10/11。

| 概览 | 额度 |
|---|---|
| ![概览](docs/images/overview.png) | ![额度](docs/images/usage.png) |
| **文件转录** | **设置** |
| ![文件转录](docs/images/files.png) | ![设置](docs/images/settings.png) |

> 截图里的数字只是演示数据。

## ✨ 主要功能

- **桌面界面**：基于 Windows 11 原生 **WebView2**（`pywebview`）重构，彻底移除了旧 Tkinter 界面，采用 PowerToys 风格的侧边导航与卡片布局，内置概览、历史、额度、文件转录、设置和日志六个页面，关窗口默认缩到托盘。默认是 **WinUI 3（Fluent 2）** 皮肤，自动跟随 Windows 深浅色和系统强调色，一键热切 **Material 3 Expressive**；底部「正在听…」悬浮条走原生 Win32 分层窗口抗锯齿绘制，LLM 流式回复弹窗也已改为无边框 WebView2 Markdown 卡片。细节见 [界面与额度说明](docs/gui-and-quota.md)。
- **两家云端识别随时切**：阿里云百炼（默认，含 `fun-asr-realtime`、`qwen-audio-4-asr-streaming`、`qwen-audio-3.1-asr-flash-streaming`）和 Google Gemini，在设置里改完马上生效，Key 和用量分开算。详见 [识别服务说明](docs/stt-providers.md)。
- **顺畅上屏**：按住 `CapsLock` 或鼠标侧键 `X2` 说话，松手约 **0.5 秒**出字（复用常驻 WebSocket 连接，流式超时自动回退整段识别）。默认用剪贴板安全粘贴整段上屏，不丢原剪贴板里的图片或文件；习惯模拟打字的话也能在设置里关掉，Windows 下会走 `SendInput` 批量 Unicode 注入，不再逐字卡顿。
- **多语言与热词**：默认自动认语言，中英混说不用切；`hot.txt` 一边同步给云端当热词表，一边在本机做音素纠错兜底；`hot-rule.txt` 用来写正则精准替换。
- **历史与一键救回**：「历史」页长期保存原文、最终文本和录音（新录音默认 24 kbps 单声道 Opus，压缩失败保留 WAV），支持搜索、分页、回放；碰到断网或识别失败，直接点「重新识别」就能拿本地录音重跑一次。
- **文件转录**：把音视频拖进「文件转录」页或拖到 exe 上，自动切块并行转写，输出 `.srt`、`.txt` 和带词级时间戳的 `.json`。
- **LLM 角色**：识别结果以角色名开头时交给对应模型处理（翻译、润色、问答等），支持直接输入或弹窗查看。
- **用量记账**：阿里云可看免费额度剩余和限流状态，Gemini 可看近 60 秒请求数 / token 进度条，附带今日 / 本月 / 累计估算费用和近 14 天柱状图。

## 🎬 快速上手

### 方式一：直接用打包版（推荐）

1. 解压 `CapsWriter-Online` 文件夹，双击 `CapsWriter-Online.exe`。
2. 配 Key：系统环境变量里如果已经有 `ALIYUN-APIKEY`（或 `DASHSCOPE_API_KEY`），打开就能用；没有的话**首次启动会弹出新手引导**，选好服务商后点链接去官网建一个 Key 贴进去就行（注意阿里云国际站和国内站 Key 不通用，选对地域）。之后随时能在「设置」里换 Key 或点「测试连接」。Gemini 的 Key 去 [AI Studio](https://aistudio.google.com/apikey) 拿。
3. 按住 `CapsLock` 说话，松手文字就会进到当前光标处。需要开机自启的话在「设置」里勾一下。

文件转录和 Opus 录音压缩需要 [FFmpeg](docs/dependencies.md)（`winget install Gyan.FFmpeg`）。

### 方式二：从源码跑

1. **装依赖**

   ```bat
   py -3.12 -m venv .venv
   .venv\Scripts\python -m pip install -r requirements.txt
   ```

   同样建议装好 [FFmpeg](docs/dependencies.md)。

2. **填 Key**：把 `.env.example` 复制一份改成 `.env`，写上 `ALIYUN-APIKEY=...` 或 `GEMINI_API_KEY=...`；或者直接放系统环境变量里。

3. **启动**：日常双击 `start_client.bat`（纯界面，无黑框）；排错用 `start_console.bat`（带控制台日志）；开机静默最小化可以用 `run_silent.vbs`。

常用命令行参数：`--minimized`（启动进托盘）、`--no-gui`（纯控制台）、`--quit`（让后台正在跑的实例退出）；传文件路径进去会自动交到「文件转录」页。程序限制单实例，重复点开会唤起已有窗口。

## ⚠️ 隐私与计费

- **你说的每句话都会发给所选的云端服务（阿里云百炼或 Google）**，这是在线版和离线版最直接的区别。
- **阿里云百炼**：按音频秒计费。默认 `fun-asr-realtime` 估算约 $0.00009/秒（$0.0054/分钟）；2026-12-30 新出的 `qwen-audio-4-asr-streaming` 国际站估算约 **$0.00005/秒**（$0.003/分钟）且自带 **36,000 秒**免费额度，在设置里填进「免费额度」就能跟踪剩余量。最终费用以百炼控制台账单为准。
- **Google Gemini**：免费层的数据可能被 Google 用于改进产品，听写私人内容建议在 AI Studio 绑卡走付费层（Tier 1 起）。Standard 估算约 $0.005/分钟（同步）或 $0.009/分钟（Live），Tier 1 同步端点限速约 10 次/分钟；遇 429 会提示并留着录音。
- 两家都不提供「按 Key 查剩余额度」的接口，「额度」页是程序本机记的流水（只存数字，不存文字和音频），权威账单请点页面里的按钮去官网看。

## 🔐 Code Signing Policy & Privacy

### 构建验证与代码签名

- **当前已启用（GitHub Actions + 溯源证明）**：所有公开发布的压缩包都由本仓库的 [release.yml](.github/workflows/release.yml) 在干净的 `windows-latest` 环境里直接从源码编出来，同时附带 `SHA256SUMS.txt` 和 GitHub Artifact Attestations 证明。不放心的话下载后可以自己验：
  ```powershell
  # 1. 算本地压缩包的 SHA-256，对照 Release 里的 SHA256SUMS.txt
  Get-FileHash .\CapsWriter-Online-<version>-win64.zip -Algorithm SHA256

  # 2. 用 GitHub CLI 验证构建溯源证明
  gh attestation verify .\CapsWriter-Online-<version>-win64.zip --owner JiangChenXuZhen
  ```
- **后续签名计划（SignPath Foundation）**：项目正在准备接入免费的开源代码签名，通过审核后发布包里的 `CapsWriter-Online.exe` 会带上正式签名：
  > Free code signing provided by [SignPath.io](https://signpath.io/), certificate by [SignPath Foundation](https://signpath.org/).
  - 仓库的 Committer / Reviewer / Approver 均由维护者 ZhenHua Qian（`JiangChenXuZhen`）本人负责。CI 里的编译（`build`）和签名发布（`sign-and-release`）拆成两个独立的 Job，编译阶段拿不到任何签名凭据。

### 权限与数据去向

- **键鼠监听与剪贴板**：本程序用全局键鼠钩子（`pynput`）只是为了抓你设定的说话热键，识别完再把字粘或打到焦点窗口里。剪贴板操作加了互斥锁，会备份并恢复图片、文件等非文本内容，前台是终端窗口时也会跳过自动 `Ctrl+C` 读选区。不会记录或上传任何按键历史。
- **没有自建服务器和遥测**：程序里没有任何开发者后台、广告、崩溃上报或使用统计。语音和可选的 LLM 润色文本只直接发给你自己选、自己填了 Key 的第三方接口（阿里云百炼、Google Gemini 或你在 `LLM/*.py` 里配的服务）。
- **本地文件**：识别历史、录音、用量数字和日志全留在程序目录（`history/`、`20xx/`、`usage/`、`logs/`）以及本机 `.env` / `user_settings.json` 里，日志会自动把 API Key 打码。

### 彻底卸载

1. 开过开机自启的话，先在「设置」里取消勾选（或者删掉注册表 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` 里的 `CapsWriterOnline`）。
2. 右键托盘点「退出」（或执行 `CapsWriter-Online.exe --quit`）关掉程序。
3. 把整个解压目录连同里面的 `history/`、`20xx/`、`usage/`、`logs/`、`.env`、`user_settings.json` 删掉。
4. 如果存在 `%LOCALAPPDATA%\CapsWriter-Online\`，一起删掉就干干净净了，不留任何后台服务或驱动。

## ⚙️ 常用配置

全部配置项都在根目录的 `config_client.py`；在界面「设置」页改过的值会存进 `user_settings.json`（只记跟默认值不同的项，删掉就还原）。

| 配置 | 默认 | 说明 |
|---|---|---|
| `stt_provider` | `'aliyun'` | `'aliyun'` 阿里云百炼 / `'gemini'` Google，见 [识别服务说明](docs/stt-providers.md) |
| `aliyun_model` | `'fun-asr-realtime'` | 也可选 `qwen-audio-4-asr-streaming` 或 `qwen-audio-3.1-asr-flash-streaming` |
| `aliyun_region` | `'sg'` | `'sg'` 新加坡（国际站）/ `'cn'` 北京（国内站），两地 Key 不通用 |
| `stt_backend` | `'live'` | `'live'` 边说边传 / `'sync'` 松手后整段上传 |
| `paste` | `True` | 默认安全剪贴板粘贴上屏；设 `False` 走 Win32 `SendInput` 批量打字 |
| `gui_theme` | `'auto'` | 默认 WinUI 3 跟随系统深浅色与强调色；也可切 `m3-auto` 等 |
| `language` | `'auto'` | `'auto'` / `'chinese'` / `'english'` 等，见 [识别语言](docs/languages.md) |
| `shortcuts` | CapsLock / X2 | 说话热键，写法见 `config_client.py` 末尾注释 |
| `file_seg_duration` | `1200` | 文件转录单块秒数（Gemini 带词级时间戳单次上限 30 分钟） |

更多文档：

- [热词怎么用](docs/hotwords.md)
- [LLM 角色怎么配](docs/llm-roles.md)
- [识别服务说明（阿里云 / Gemini）](docs/stt-providers.md)
- [识别语言配置](docs/languages.md)
- [文件转录说明](docs/file-transcription.md)
- [常见问题](docs/faq.md)
- [更新日志](docs/CHANGELOG.md)

## 🧱 工作流程

```
热键 ─▶ 采集录音（自动协商采样率）─▶ 抗混叠重采样 16k/int16
                                         │
              ┌──────────────────────────┴──────────────────────────┐
              ▼                                                     ▼
   流式（边说边推）                                      整段（松手后突发上传）
   AliyunBackend.open_live（常驻 WebSocket）             AliyunBackend.transcribe
   或 GeminiLiveBackend                                  或 GeminiSyncBackend
              └────────────── 失败自动回退 ─────────────────────────┘
                                         ▼
                              RecognitionMessage
                                         ▼
   ITN / 中英间距 → 热词 RAG → 去末尾标点 → 正则规则 → LLM 角色（可选）
                                         ▼
                  安全剪贴板粘贴 / SendInput 打字 ─▶ 录音归档 + 日记
```

核心代码分在 `core/client/stt/`（识别后端、连接池、热词表与错误映射）、`core/client/webui/` + `ui-web/`（WebView2 宿主、JSON API 桥接与 Fluent 2 / M3 双皮肤前端）、`core/client/gui/`（原生 Win32 分层悬浮条、动态取色与控制器）和 `core/client/output/`（剪贴板与批量输入）。主线程运行 WebView2 界面，音频采集和云端识别都在后台线程通过事件总线通信。

## 🧪 运行测试

```bat
.venv\Scripts\python -m pytest -m "not integration"    :: 离线单元测试，不联网
set RUN_INTEGRATION=1 && .venv\Scripts\python -m pytest tests\test_integration_aliyun.py -v   :: 阿里云联网测试
set RUN_INTEGRATION=1 && .venv\Scripts\python -m pytest tests\test_integration.py -v           :: Gemini 联网测试
```

## 📦 本地打包

```bat
cd src
.venv\Scripts\python -m pip install -r requirements-dev.txt
powershell -File scripts\build_exe.ps1
```

产物会输出到同级的 `..\runtime\`，保留那里的 `.env`、`user_settings.json`、`history\`、`20xx\`、`usage\`、`logs\`、`LLM\` 和改过的 `hot.txt`，并在同步后清理临时 `build\` 与 `dist_stage\`。如果旧版正在跑，可以带 `-StopRunning` 先退掉再覆盖。

## 🙏 致谢

本项目基于 [HaujetZhao/CapsWriter-Offline](https://github.com/HaujetZhao/CapsWriter-Offline)（MIT 协议，见 `LICENSE`），热词、LLM 角色、快捷键和托盘框架沿用了原项目的积累。
