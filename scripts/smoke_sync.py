# coding: utf-8
"""
阶段 0 冒烟实验：Gemini 3.5 Transcribe 同步端点（Interactions API）

验证：
  1. 内联 base64 音频是否可用（对比 Files API 上传）
  2. output_text 与 steps 的真实形状
  3. mode / language_codes / custom_vocabulary 的准确写法
  4. 互斥组合的报错信息
  5. 往返延迟

用法：
  .venv\\Scripts\\python scripts\\smoke_sync.py [音频文件，默认 scripts/samples/mixed.wav]

只读 GEMINI_API_KEY 环境变量（或 .env），不打印 Key。
"""

import base64
import json
import mimetypes
import os
import sys
import time
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / '.env')

MODEL = os.environ.get('GEMINI_MODEL_SYNC', 'gemini-3.5-transcribe')
BASE = 'https://generativelanguage.googleapis.com/v1beta'
KEY = os.environ.get('GEMINI_API_KEY', '')

if not KEY:
    sys.exit('未设置 GEMINI_API_KEY')

client = httpx.Client(timeout=60, headers={'x-goog-api-key': KEY, 'Content-Type': 'application/json'})


def post(body: dict) -> tuple[int, dict | str, float]:
    t = time.perf_counter()
    r = client.post(f'{BASE}/interactions', json=body)
    dt = time.perf_counter() - t
    try:
        return r.status_code, r.json(), dt
    except Exception:
        return r.status_code, r.text[:500], dt


def show(title: str, result) -> None:
    code, data, dt = result
    print(f'\n=== {title}  [HTTP {code}, {dt:.2f}s]')
    if isinstance(data, dict):
        text = data.get('output_text')
        if text is None:
            # 从 steps 里拼文本
            parts = []
            for st in data.get('steps', []) or []:
                for c in st.get('content', []) or []:
                    if c.get('text'):
                        parts.append(c['text'])
            text = ''.join(parts) or None
        print('文本:', text)
        if code != 200 or text is None:
            print(json.dumps(data, ensure_ascii=False, indent=2)[:1500])
    else:
        print(data)


def main() -> None:
    audio = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / 'scripts' / 'samples' / 'mixed.wav'
    mime = mimetypes.guess_type(audio.name)[0] or 'audio/wav'
    raw = audio.read_bytes()
    b64 = base64.b64encode(raw).decode()
    print(f'音频: {audio}  {len(raw)/1024:.0f} KB  {mime}')

    # 1. 预热（TLS 握手）
    t = time.perf_counter()
    client.get(f'{BASE}/models/{MODEL}')
    print(f'预热 models.get: {time.perf_counter()-t:.2f}s')

    # 2. 内联 base64：试几种字段名
    inline_variants = {
        'inline data': {'type': 'audio', 'data': b64, 'mime_type': mime},
        'inline content': {'type': 'audio', 'content': b64, 'mime_type': mime},
        'inline inline_data': {'type': 'audio', 'inline_data': {'data': b64, 'mime_type': mime}},
    }
    winner = None
    for name, item in inline_variants.items():
        res = post({'model': MODEL, 'input': [item]})
        show(name, res)
        if res[0] == 200 and winner is None:
            winner = name

    print(f'\n>>> 内联 base64 可用的写法: {winner}')

    # 3. Files API 上传对比
    t = time.perf_counter()
    up = client.post(
        'https://generativelanguage.googleapis.com/upload/v1beta/files',
        headers={'x-goog-api-key': KEY, 'X-Goog-Upload-Protocol': 'raw',
                 'Content-Type': mime},
        content=raw,
    )
    print(f'\nFiles API 上传: HTTP {up.status_code}, {time.perf_counter()-t:.2f}s')
    if up.status_code == 200:
        f = up.json().get('file', up.json())
        uri = f.get('uri')
        res = post({'model': MODEL, 'input': [{'type': 'audio', 'uri': uri, 'mime_type': f.get('mimeType', mime)}]})
        show('Files API uri', res)
        # 3.1 smart 模式 + language_codes
        res = post({'model': MODEL,
                    'input': [{'type': 'audio', 'uri': uri, 'mime_type': mime}],
                    'generation_config': {'transcription_config': {'mode': 'smart', 'language_codes': []}}})
        show('Files API + smart', res)
    else:
        print(up.text[:500])

    # 4. 内联（若可用）下的各种配置
    if winner:
        item = inline_variants[winner]
        cfgs = {
            'smart': {'mode': 'smart'},
            'verbatim': {'mode': {'type': 'verbatim'}},
            'smart + vocab': {'mode': 'smart', 'custom_vocabulary': ['Kubernetes', 'BigQuery', 'CapsWriter']},
            'vocab only': {'custom_vocabulary': ['Kubernetes', 'BigQuery', 'CapsWriter']},
            'zh-Hans + en': {'language_codes': ['cmn-Hans-CN', 'en-US']},
            'verbatim + word ts': {'mode': {'type': 'verbatim', 'timestamp_granularities': ['word']}},
            '互斥: smart + word ts': {'mode': {'type': 'smart', 'timestamp_granularities': ['word']}},
            '互斥: vocab + word ts': {'mode': {'type': 'verbatim', 'timestamp_granularities': ['word']},
                                      'custom_vocabulary': ['Kubernetes']},
        }
        for name, cfg in cfgs.items():
            res = post({'model': MODEL, 'input': [item], 'generation_config': {'transcription_config': cfg}})
            show(name, res)
            if name == 'verbatim + word ts' and res[0] == 200 and isinstance(res[1], dict):
                words = [a for st in res[1].get('steps', []) for c in st.get('content', [])
                         for a in c.get('annotations', []) or [] if a.get('type') == 'word_info']
                print('word_info 条数:', len(words), '前 5 条:', words[:5])
                (ROOT / 'tests' / 'fixtures').mkdir(parents=True, exist_ok=True)
                (ROOT / 'tests' / 'fixtures' / 'sync_word_ts.json').write_text(
                    json.dumps(res[1], ensure_ascii=False, indent=2), encoding='utf-8')

        # 5. 延迟：连续 3 次短请求
        lat = []
        for _ in range(3):
            t = time.perf_counter()
            post({'model': MODEL, 'input': [item], 'generation_config': {'transcription_config': {'mode': 'smart'}}})
            lat.append(time.perf_counter() - t)
        print(f'\n连续 3 次 smart 往返: {[f"{x:.2f}s" for x in lat]}')


if __name__ == '__main__':
    main()
