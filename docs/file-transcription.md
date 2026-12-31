# 文件转录功能如何使用

## 基本用法

把音视频文件**拖到 `start_client.bat` 上**松开，或者命令行：

```bat
.venv\Scripts\python start_client.py a.mp4 b.mp3
```

每个文件会生成同名的：

| 文件 | 内容 |
|---|---|
| `.srt` | 字幕 |
| `.txt` | 按标点切好行的文本（一行一句），可手工修改 |
| `.json` | 每个字/词的时间戳（`tokens` + `timestamps`） |
| `.merge.txt` | 未切分的长文本（默认不生成，`file_save_merge = True` 开启） |

需要 [FFmpeg](dependencies.md) 和当前识别服务的 API Key（阿里云 `ALIYUN-APIKEY` / Gemini `GEMINI_API_KEY`）。

用阿里云时，文件也走实时识别的协议、整段快速灌入，实测约 10 倍速（21 分钟的音频约 2 分钟），超长文件自动切块并发。需要区分说话人的会议录音，见 [识别服务说明](stt-providers.md) 里 `scripts\fun_asr_transcribe.py` 的用法。

## 手工修改字幕后重新生成

自动生成的字幕总会有错字、分行不准。改 `.txt`（保持一行一句），再把这个 `.txt`（或 `.srt`、`.json`）拖到 `start_client.bat` 上，会根据 `.json` 里的时间戳重新对齐生成 `.srt`。

## 它是怎么处理长音频的

1. `ffmpeg` 把音视频抽成 16kHz 单声道临时 WAV（落盘，不占内存）。
2. 按 `file_seg_duration`（默认 1200 秒 = 20 分钟）切块，**切点自动挑在静音处**，避免切在词中间；块与块之间重叠 `file_seg_overlap`（默认 4 秒）。
3. 每块走同步端点：`verbatim` 模式 + **词级时间戳**，同时最多 `file_concurrency`（默认 2）块并发上传。
4. 每块的词级时间戳加上块起点偏移，用 SequenceMatcher 对重叠部分去重合并。
5. 热词替换后输出字幕，临时 WAV 删除。

## 限制与取舍

- **词级时间戳与自定义词表、smart 模式互斥**：出字幕时不带云端词表，只靠客户端 `hot.txt` 替换兜底。
- 官方提示开启词级时间戳**可能降低准确率**；实测数字、专有名词偶有退化。
- 单次最长 30 分钟（词级时间戳时），所以默认每块 20 分钟，留余量。
- 同步端点 Tier 1 限额 10 次/分钟：长音频的块数很少，一般不会触发；触发 429 时会自动等待后重试（最多等 2 分钟）。
- 大块（超过 8MB）走 Files API 上传，识别完立即删除云端副本。
- 说话人区分（diarization）接口已预留（`SttOptions.diarization`），第一版没有开放配置。

## 相关配置

```python
file_seg_duration = 1200    # 每块秒数
file_seg_overlap = 4        # 块间重叠秒数
file_concurrency = 2        # 同时上传几块
file_save_srt = True
file_save_txt = True
file_save_json = True
file_save_merge = False
```
