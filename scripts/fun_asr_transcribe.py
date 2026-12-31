#!/usr/bin/env python3
"""
fun_asr_transcribe.py — 用阿里云 Fun-ASR 把录音转成文字（适合中英混说）

用法：
  python fun_asr_transcribe.py 录音.m4a
  python fun_asr_transcribe.py 录音.m4a --hotwords hotwords.txt
  python fun_asr_transcribe.py 会议.mp3 --speakers          # 区分说话人（自动判断人数）
  python fun_asr_transcribe.py 会议.mp3 --speakers 3        # 提示大约 3 个人
  python fun_asr_transcribe.py https://example.com/a.mp3    # 也可以直接给公网 URL

准备：
  pip install requests
  macOS / Linux:        export DASHSCOPE_API_KEY=sk-xxx
  Windows PowerShell:   $env:DASHSCOPE_API_KEY="sk-xxx"
  （可选）设置 DASHSCOPE_WORKSPACE_ID=你的业务空间ID，改用新的专属域名

说明：
  - 默认用新加坡地域（国际站）。国内站账号请加 --region cn。
  - 本地文件会先上传到阿里云百炼的免费临时空间（48 小时后自动删除）。
  - 中英混说时不要指定语言，模型会自动识别；热词会自动标注中/英文。
  - 结果保存为 同名.txt（带时间戳）和 同名.json（完整原始结果）。
"""

import argparse
import hashlib
import json
import os
import sys
import time
import uuid
from pathlib import Path

import requests

REGIONS = {
    # 地域: (默认域名, 专属域名模板)
    "sg": ("https://dashscope-intl.aliyuncs.com/api/v1",
           "https://{ws}.ap-southeast-1.maas.aliyuncs.com/api/v1"),
    "cn": ("https://dashscope.aliyuncs.com/api/v1",
           "https://{ws}.cn-beijing.maas.aliyuncs.com/api/v1"),
}

VOCAB_PREFIX = "mixasr"          # 热词表前缀：仅小写字母和数字，最多 10 个字符
DEFAULT_WEIGHT = 4               # 官方建议权重
CACHE_FILE_SUFFIX = ".vocab.json"


class AsrError(Exception):
    pass


# ---------------------------------------------------------------- 热词文件

def _has_kana(text):
    return any("぀" <= ch <= "ヿ" for ch in text)


def load_hotwords(path):
    """读取热词文件：每行一个词，可选 `词|权重`，# 开头为注释。"""
    words, seen = [], set()
    lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
    for no, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        text, _, w = line.partition("|")
        text = " ".join(text.split())
        if not text:
            continue
        try:
            weight = int(w) if w.strip() else DEFAULT_WEIGHT
        except ValueError:
            raise AsrError(f"热词文件第 {no} 行：权重必须是 1–5 的整数（{raw!r}）")
        if not 1 <= weight <= 5:
            raise AsrError(f"热词文件第 {no} 行：权重必须在 1–5 之间（{raw!r}）")

        if text.isascii():
            if len(text.split()) > 7:
                raise AsrError(f"热词文件第 {no} 行：英文热词最多 7 个单词（{text!r}）")
            lang = "en"
        else:
            if len(text) > 15:
                raise AsrError(f"热词文件第 {no} 行：含中文的热词最多 15 个字符（{text!r}）")
            lang = "ja" if _has_kana(text) else "zh"

        if text.lower() in seen:
            continue
        seen.add(text.lower())
        words.append({"text": text, "weight": weight, "lang": lang})

    if not words:
        raise AsrError(f"热词文件里没有可用的词：{path}")
    return words


# ---------------------------------------------------------------- 结果格式化

def fmt_ts(ms):
    s = int(ms or 0) // 1000
    h, m, s = s // 3600, s % 3600 // 60, s % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def result_to_text(result):
    """把识别结果 JSON 转成带时间戳的纯文本。"""
    transcripts = result.get("transcripts") or []
    multi_channel = len(transcripts) > 1
    lines = []
    for tr in transcripts:
        if multi_channel:
            lines.append(f"=== 声道 {tr.get('channel_id', '?')} ===")
        sentences = tr.get("sentences") or []
        for sen in sentences:
            text = (sen.get("text") or "").strip()
            if not text:
                continue
            spk = sen.get("speaker_id")
            tag = f"说话人{int(spk) + 1}：" if spk is not None else ""
            lines.append(f"[{fmt_ts(sen.get('begin_time'))}] {tag}{text}")
        if not sentences and (tr.get("text") or "").strip():
            lines.append(tr["text"].strip())
        if multi_channel:
            lines.append("")
    return "\n".join(lines).strip() + "\n"


# ---------------------------------------------------------------- API 客户端

class FunASR:
    def __init__(self, api_key, base_url, model="fun-asr", session=None):
        self.base = base_url.rstrip("/")
        self.model = model
        self.s = session or requests.Session()
        self.s.headers["Authorization"] = f"Bearer {api_key}"

    @staticmethod
    def _check(resp, what):
        if resp.status_code == 200:
            return resp.json()
        hint = ""
        if resp.status_code in (401, 403):
            hint = ("\n提示：检查 API Key 是否正确，以及是否和地域匹配"
                    "（新加坡和北京的 Key 不通用，国内站账号请加 --region cn）。")
        raise AsrError(f"{what}失败（HTTP {resp.status_code}）：{resp.text[:500]}{hint}")

    # ---- 上传本地文件到百炼临时空间，返回 oss:// 地址
    def upload(self, path):
        path = Path(path)
        resp = self.s.get(f"{self.base}/uploads",
                          params={"action": "getPolicy", "model": self.model}, timeout=30)
        policy = self._check(resp, "获取上传凭证")["data"]

        size_mb = path.stat().st_size / 1024 / 1024
        limit = float(policy.get("max_file_size_mb") or 0)
        if limit and size_mb > limit:
            raise AsrError(f"文件 {size_mb:.0f} MB，超过临时空间上限 {limit:.0f} MB。"
                           "可以先压缩成 mp3/m4a，或自己放到 OSS 后传 URL。")

        # 用随机英文文件名，避免中文/空格文件名出问题
        key = f"{policy['upload_dir']}/{uuid.uuid4().hex}{path.suffix.lower()}"
        with open(path, "rb") as f:
            form = {
                "OSSAccessKeyId": (None, policy["oss_access_key_id"]),
                "Signature": (None, policy["signature"]),
                "policy": (None, policy["policy"]),
                "x-oss-object-acl": (None, policy["x_oss_object_acl"]),
                "x-oss-forbid-overwrite": (None, policy["x_oss_forbid_overwrite"]),
                "key": (None, key),
                "success_action_status": (None, "200"),
                "file": (Path(key).name, f),   # file 必须是最后一个字段
            }
            # 直接传给 OSS，不能带百炼的 Authorization 头
            resp = requests.post(policy["upload_host"], files=form, timeout=600)
        if resp.status_code != 200:
            raise AsrError(f"上传文件失败（HTTP {resp.status_code}）：{resp.text[:500]}")
        return f"oss://{key}"

    # ---- 热词表
    def _custom(self, payload):
        resp = self.s.post(f"{self.base}/services/audio/asr/customization",
                           json={"model": "speech-biasing", "input": payload}, timeout=30)
        return self._check(resp, f"热词操作 {payload['action']} ")

    def ensure_vocabulary(self, words, cache_path):
        """创建或更新热词表，并把 ID 缓存在本地，避免每次新建（每个账号最多 10 个表）。"""
        digest = hashlib.sha256(
            json.dumps(words, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]
        cache_key = f"{self.base}|{self.model}"
        cache = {}
        if cache_path.exists():
            try:
                cache = json.loads(cache_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                cache = {}
        entry = cache.get(cache_key)
        vid = entry.get("vocabulary_id") if entry else None

        if vid and entry.get("hash") == digest:
            print(f"使用已有热词表 {vid}（{len(words)} 个词）")
        else:
            if vid:
                try:
                    self._custom({"action": "update_vocabulary",
                                  "vocabulary_id": vid, "vocabulary": words})
                    print(f"已更新热词表 {vid}（{len(words)} 个词）")
                except AsrError as e:
                    print(f"更新旧热词表失败，改为新建：{e}")
                    vid = None
            if not vid:
                out = self._custom({"action": "create_vocabulary", "target_model": self.model,
                                    "prefix": VOCAB_PREFIX, "vocabulary": words})
                vid = out["output"]["vocabulary_id"]
                print(f"已创建热词表 {vid}（{len(words)} 个词）")
            cache[cache_key] = {"vocabulary_id": vid, "hash": digest}
            cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")

        # 等热词表就绪
        for _ in range(15):
            status = self._custom({"action": "query_vocabulary",
                                   "vocabulary_id": vid})["output"].get("status")
            if status == "OK":
                return vid
            time.sleep(2)
        print("提示：热词表还没就绪，本次识别可能用不上热词。")
        return vid

    # ---- 识别任务
    def submit(self, file_url, vocabulary_id=None, speakers=None):
        params = {}   # 新域名要求必须带 parameters，哪怕是空对象
        if vocabulary_id:
            params["vocabulary_id"] = vocabulary_id
        if speakers is not None:
            params["diarization_enabled"] = True
            if speakers >= 2:
                params["speaker_count"] = speakers
        headers = {"Content-Type": "application/json", "X-DashScope-Async": "enable"}
        if file_url.startswith("oss://"):
            headers["X-DashScope-OssResourceResolve"] = "enable"
        body = {"model": self.model, "input": {"file_urls": [file_url]}, "parameters": params}
        resp = self.s.post(f"{self.base}/services/audio/asr/transcription",
                           json=body, headers=headers, timeout=30)
        return self._check(resp, "提交识别任务")["output"]["task_id"]

    def wait(self, task_id, timeout=4 * 3600):
        start, last, delay = time.time(), None, 2.0
        labels = {"PENDING": "排队中…（通常几分钟内开始）", "RUNNING": "识别中…",
                  "SUCCEEDED": "完成"}
        while True:
            out = self._check(self.s.get(f"{self.base}/tasks/{task_id}", timeout=30),
                              "查询任务")["output"]
            status = out.get("task_status")
            if status != last:
                print(labels.get(status, status))
                last = status
            if status not in ("PENDING", "RUNNING"):
                break
            if time.time() - start > timeout:
                raise AsrError(f"等待超时，任务 ID：{task_id}")
            time.sleep(delay)
            delay = min(delay * 1.5, 15)

        results = out.get("results") or []
        sub = results[0] if results else {}
        if status != "SUCCEEDED" or sub.get("subtask_status") != "SUCCEEDED":
            code = sub.get("code") or out.get("code") or status
            msg = sub.get("message") or out.get("message") or ""
            raise AsrError(f"识别失败：{code} {msg}".strip())
        return sub["transcription_url"]

    @staticmethod
    def fetch_result(url):
        resp = requests.get(url, timeout=120)   # 签名链接，不带 Authorization
        if resp.status_code != 200:
            raise AsrError(f"下载识别结果失败（HTTP {resp.status_code}）")
        return resp.json()


# ---------------------------------------------------------------- 命令行

def build_base_url(region):
    default, template = REGIONS[region]
    ws = os.environ.get("DASHSCOPE_WORKSPACE_ID", "").strip()
    return template.format(ws=ws) if ws else default


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass

    ap = argparse.ArgumentParser(description="用阿里云 Fun-ASR 转写录音（适合中英混说）")
    ap.add_argument("audio", help="本地音视频文件路径，或公网 http(s) 地址")
    ap.add_argument("--hotwords", type=Path, help="热词文件（每行一个词，可选 `词|权重`）")
    ap.add_argument("--speakers", nargs="?", const=0, type=int, metavar="N",
                    help="区分说话人；可选给出大概人数 N（2–100）")
    ap.add_argument("--region", choices=REGIONS, default="sg",
                    help="sg=新加坡/国际站（默认），cn=北京/国内站")
    ap.add_argument("--model", default="fun-asr", help="模型名，默认 fun-asr")
    ap.add_argument("--out", type=Path, help="输出 txt 路径（默认与音频同名）")
    args = ap.parse_args(argv)

    api_key = os.environ.get("DASHSCOPE_API_KEY", "").strip()
    if not api_key:
        print("请先设置环境变量 DASHSCOPE_API_KEY（在百炼控制台创建 API Key）。", file=sys.stderr)
        return 2
    if args.speakers is not None and args.speakers != 0 and not 2 <= args.speakers <= 100:
        print("--speakers 的人数需在 2–100 之间。", file=sys.stderr)
        return 2

    is_url = args.audio.startswith(("http://", "https://"))
    if is_url:
        out_txt = args.out or Path("transcript.txt")
    else:
        src = Path(args.audio).expanduser()
        if not src.is_file():
            print(f"找不到文件：{src}", file=sys.stderr)
            return 2
        out_txt = args.out or src.with_suffix(".txt")
    out_json = out_txt.with_suffix(".json")

    asr = FunASR(api_key, build_base_url(args.region), model=args.model)
    try:
        vocab_id = None
        if args.hotwords:
            words = load_hotwords(args.hotwords)
            cache_path = args.hotwords.with_name(args.hotwords.name + CACHE_FILE_SUFFIX)
            vocab_id = asr.ensure_vocabulary(words, cache_path)

        if is_url:
            file_url = args.audio
        else:
            print(f"上传 {src.name} …")
            file_url = asr.upload(src)

        task_id = asr.submit(file_url, vocabulary_id=vocab_id, speakers=args.speakers)
        print(f"已提交，任务 ID：{task_id}")
        result = asr.fetch_result(asr.wait(task_id))
    except (AsrError, requests.RequestException) as e:
        print(f"出错了：{e}", file=sys.stderr)
        return 1

    text = result_to_text(result)
    out_txt.write_text(text, encoding="utf-8")
    out_json.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n" + text)
    print(f"已保存：{out_txt}  （完整结果：{out_json}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
