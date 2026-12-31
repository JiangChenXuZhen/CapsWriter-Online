# coding: utf-8
"""
阶段 0 冒烟实验：Gemini 3.5 Transcribe Live 端点（WebSocket，经 google-genai SDK）

验证：
  1. LiveConnectConfig / AudioTranscriptionConfig 的真实字段
  2. 按住说话该用手动活动检测（activity_start/end）还是 audio_stream_end
  3. 临时 / 定稿事件的顺序，松手后多久拿到定稿
  4. 建连耗时

用法：
  .venv\\Scripts\\python scripts\\smoke_live.py [音频文件] [--mode manual|stream_end|both] [--smart|--verbatim]

音频按真实时间节奏（100ms 一块）推送，模拟按住说话；结束后统计松手→定稿延迟。
"""

import asyncio
import os
import sys
import time
import wave
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import types

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / '.env')

MODEL = os.environ.get('GEMINI_MODEL_LIVE', 'gemini-3.5-transcribe-live')
CHUNK_MS = 100


def read_pcm(path: Path) -> bytes:
    with wave.open(str(path), 'rb') as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1 and w.getsampwidth() == 2, '需要 16k/单声道/16bit wav'
        return w.readframes(w.getnframes())


def build_config(mode: str, smart: bool, manual: bool) -> types.LiveConnectConfig:
    kwargs = dict(
        response_modalities=['TEXT'],
        input_audio_transcription=types.AudioTranscriptionConfig(
            language_codes=[],
            mode='SMART' if smart else 'VERBATIM',
        ),
    )
    if manual:
        kwargs['realtime_input_config'] = types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(disabled=True)
        )
    return types.LiveConnectConfig(**kwargs)


async def run_once(client, pcm: bytes, *, manual: bool, smart: bool, realtime: bool = True) -> None:
    label = f'{"手动活动检测" if manual else "audio_stream_end"} / {"SMART" if smart else "VERBATIM"}'
    print(f'\n====== {label} ======')
    config = build_config('', smart, manual)

    t0 = time.perf_counter()
    events: list[tuple[float, str, str]] = []
    t_release = None

    async with client.aio.live.connect(model=MODEL, config=config) as session:
        t_connected = time.perf_counter()
        print(f'建连耗时: {t_connected - t0:.2f}s')

        async def receiver():
            async for msg in session.receive():
                now = time.perf_counter()
                sc = msg.server_content
                if sc is None:
                    events.append((now, 'other', repr(msg)[:200]))
                    continue
                if getattr(sc, 'interim_input_transcription', None) and sc.interim_input_transcription.text:
                    events.append((now, 'interim', sc.interim_input_transcription.text))
                if getattr(sc, 'input_transcription', None) and sc.input_transcription.text:
                    events.append((now, 'final', sc.input_transcription.text))
                if getattr(sc, 'turn_complete', None):
                    events.append((now, 'turn_complete', ''))
                if getattr(sc, 'generation_complete', None):
                    events.append((now, 'generation_complete', ''))

        rx = asyncio.create_task(receiver())

        if manual:
            await session.send_realtime_input(activity_start=types.ActivityStart())

        step = 16000 * 2 * CHUNK_MS // 1000
        t_start = time.perf_counter()
        for i in range(0, len(pcm), step):
            await session.send_realtime_input(
                audio=types.Blob(data=pcm[i:i + step], mime_type='audio/pcm;rate=16000'))
            if realtime:
                await asyncio.sleep(CHUNK_MS / 1000)

        t_release = time.perf_counter()
        print(f'推送完成: 音频 {len(pcm)/32000:.1f}s, 实际用时 {t_release - t_start:.1f}s')
        if manual:
            await session.send_realtime_input(activity_end=types.ActivityEnd())
        else:
            await session.send_realtime_input(audio_stream_end=True)

        # 等定稿：收到 final / turn_complete 后再多等 1.5s 看有没有后续事件
        deadline = time.perf_counter() + 20
        last_len = 0
        quiet_since = None
        while time.perf_counter() < deadline:
            await asyncio.sleep(0.05)
            if len(events) != last_len:
                last_len = len(events)
                quiet_since = time.perf_counter()
            if quiet_since and any(e[1] in ('final', 'turn_complete') for e in events) \
                    and time.perf_counter() - quiet_since > 1.5:
                break
        rx.cancel()
        try:
            await rx
        except (asyncio.CancelledError, Exception):
            pass

    print('事件时间线（相对松手）:')
    for t, kind, text in events:
        print(f'  {t - t_release:+.2f}s  {kind:18s} {text}')
    finals = [e for e in events if e[1] == 'final']
    if finals:
        print(f'>>> 松手→第一条定稿: {finals[0][0] - t_release:.2f}s；定稿共 {len(finals)} 条')
        print('>>> 定稿拼接:', ''.join(e[2] for e in finals))
    else:
        print('>>> 没有收到定稿事件')


async def main() -> None:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument('audio', nargs='?', default=str(ROOT / 'scripts' / 'samples' / 'mixed.wav'))
    ap.add_argument('--mode', choices=['manual', 'stream_end', 'both'], default='both')
    ap.add_argument('--verbatim', action='store_true')
    ns = ap.parse_args()
    audio, mode, smart = Path(ns.audio), ns.mode, not ns.verbatim

    key = os.environ.get('GEMINI_API_KEY')
    if not key:
        sys.exit('未设置 GEMINI_API_KEY')
    client = genai.Client(api_key=key)
    pcm = read_pcm(audio)
    print(f'音频: {audio}  {len(pcm)/32000:.1f}s   模型: {MODEL}')

    if mode in ('stream_end', 'both'):
        await run_once(client, pcm, manual=False, smart=smart)
    if mode in ('manual', 'both'):
        await run_once(client, pcm, manual=True, smart=smart)


if __name__ == '__main__':
    asyncio.run(main())
