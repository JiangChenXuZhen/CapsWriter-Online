# 环境依赖安装说明

## Python 与依赖

需要 Windows 10/11 和 Python 3.12 或更高版本。

```bat
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

`start_client.bat` 会优先使用项目里的 `.venv`。

## VC++ 运行库

部分依赖（numpy、scipy 等）需要 VC++ 运行库。如果启动时提示缺少 DLL，说明系统未安装。

**下载安装**：<https://aka.ms/vs/17/release/vc_redist.x64.exe>

直接下载安装即可，一般安装一次后系统里的所有程序都能用。


## FFmpeg

文件转录功能需要调用 `ffmpeg` 来提取音视频文件的音频流；录音文件也会用它压缩成 mp3（没有则存 wav）。

安装方式（任选其一）：

1. `winget install Gyan.FFmpeg`
2. 访问 <https://ffmpeg.org/download.html>，推荐从 **gyan.dev** 下载：<https://www.gyan.dev/ffmpeg/builds/ffmpeg-git-full.7z>，解压后将 `ffmpeg/bin` 文件夹路径添加到系统 PATH 环境变量中


## 阿里云百炼 API Key（默认的识别服务）

1. 到阿里云百炼控制台（国际站 <https://modelstudio.console.alibabacloud.com/>，国内站 <https://bailian.console.aliyun.com/>）开通语音识别并创建 API Key。**国际站和国内站的 Key 不通用**，程序里「设置 → 地域」要选对（默认国际站）
2. 放进系统环境变量 `ALIYUN-APIKEY`（也认 `DASHSCOPE_API_KEY`），程序会自动读取；或打开程序界面「设置」页点「设置 / 更换 Key…」粘贴（保存到程序目录的 `.env`，立即生效）；也可以手动复制 `.env.example` 为 `.env` 并填入 `ALIYUN-APIKEY=你的Key`
3. 详见 [识别服务说明](stt-providers.md)

## Gemini API Key（可选，在「设置 → 识别服务」里切到 Gemini 才需要）

1. 到 <https://aistudio.google.com/apikey> 创建 Key
2. 打开程序界面的「设置」页，点「设置 / 更换 Key…」粘贴（保存到程序目录的 `.env`，立即生效）；也可以手动复制 `.env.example` 为 `.env` 并填入 `GEMINI_API_KEY=你的Key`，或设成系统环境变量
3. **听写个人内容请在 AI Studio 绑定计费（Tier 1 起）**：免费层的数据可能被 Google 用于改进产品
