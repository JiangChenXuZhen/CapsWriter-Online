# 识别语言如何配置

在线版默认**自动检测**语言，中英夹杂也能识别。

- **Gemini 3.5 Transcribe** 支持 85+ 种语言，下面的配置方法完整适用。
- **阿里云百炼**（默认）：`language = 'auto'` 时由模型自动判断（推荐，中英混说最好用）；指定**单一**语言（`'chinese'` / `'english'` / `'japanese'` 等）时作为 `language_hints` 提示发给云端；指定多个语言（`['cmn-Hans-CN', 'en-US']`）时，阿里云一次只接受一个提示，所以会按自动检测处理。`fun-asr-realtime` 覆盖中文（含方言）、英语、日语等 30 种语言。

## 配置方法

在 `config_client.py` 中：

```python
language = 'auto'
```

### 1. 易读的语言名

| `language` | 实际发给云端的 `language_codes` |
|---|---|
| `'auto'`（默认） | `[]`（自动检测） |
| `'chinese'` | `['cmn-Hans-CN']` |
| `'cantonese'` | `['yue-Hant-HK']` |
| `'english'` | `['en-US']` |
| `'japanese'` / `'korean'` | `['ja-JP']` / `['ko-KR']` |
| `'german'` / `'french'` / `'russian'` | `['de-DE']` / `['fr-FR']` / `['ru-RU']` |
| `'spanish'` | `['es-419']` |
| `'portuguese'` | `['pt-BR']` |
| `'arabic'` | `['ar-EG']` |
| `'hindi'` / `'thai'` / `'vietnamese'` / `'indonesian'` | `['hi-IN']` / `['th-TH']` / `['vi-VN']` / `['id-ID']` |

### 2. 直接写 BCP-47 代码

```python
language = 'en-GB'                      # 单个
language = ['cmn-Hans-CN', 'en-US']     # 多语言提示：主要说中文，夹英文
```

完整代码表见 [官方模型页](https://ai.google.dev/gemini-api/docs/models/gemini-3.5-transcribe)。

## 怎么选

- **说中文夹英文**：保持 `'auto'`，或写 `['cmn-Hans-CN', 'en-US']`。
- **只说一种语言且识别总是跑偏**：指定那一种语言。
- 指定语言只是**偏向**，不是硬限制。

## 繁体中文

Gemini 没有「繁体中文」的语言代码。想要繁体输出，用客户端转换：

```python
traditional_convert = True
traditional_locale = 'zh-hant'    # 'zh-hant' 标准繁体, 'zh-tw' 台湾, 'zh-hk' 香港
```

## 一个已知现象

文件转录使用「词级时间戳」，该模式下模型返回的中文常是**繁体字**（实测，即使指定了 `cmn-Hans-CN` 也是）。客户端会按 `traditional_convert` 自动统一：默认转回简体，开启繁体转换则转成你指定的繁体地区。
