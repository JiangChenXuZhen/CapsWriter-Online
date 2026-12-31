# coding: utf-8
"""无损备份现有日记、录音、用量与日志。只读源文件，不重新编码旧录音。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path


def _append_file(archive, source, name_in_zip):
    size = source.stat().st_size
    digest = hashlib.sha256()
    info = zipfile.ZipInfo.from_file(source, name_in_zip)
    info.compress_type = zipfile.ZIP_STORED if source.suffix.lower() in {'.mp3', '.opus', '.ogg', '.flac', '.m4a'} else zipfile.ZIP_DEFLATED
    info._compresslevel = 9
    copied = 0
    with source.open('rb') as src, archive.open(info, 'w') as dst:
        while copied < size:
            block = src.read(min(1024 * 1024, size - copied))
            if not block:
                raise OSError(f'备份期间文件发生截断：{source}')
            dst.write(block)
            digest.update(block)
            copied += len(block)
    return {'path': name_in_zip, 'bytes': copied, 'sha256': digest.hexdigest()}


def archive_history(base: Path, output: Path | None = None) -> dict:
    base = Path(base).resolve()
    output = Path(output or base / 'history' / 'backups').resolve()
    output.mkdir(parents=True, exist_ok=True)
    name = f'history-{datetime.now():%Y%m%d-%H%M%S-%f}.zip'
    target = output / name
    pending = output / (name + '.tmp')
    roots = [base]
    packaged = base / 'dist' / 'CapsWriter-Online'
    if packaged.is_dir():
        roots.append(packaged)
    if base.name in ('src', 'runtime'):
        sibling = base.parent / ('runtime' if base.name == 'src' else 'src')
        if sibling.is_dir():
            roots.append(sibling)
    rel_base = base.parent if any(not r.is_relative_to(base) for r in roots) else base
    sources = []
    for root in roots:
        folders = [p for p in root.glob('20[0-9][0-9]') if p.is_dir()]
        folders += [root / 'logs', root / 'usage']
        for folder in folders:
            if folder.is_dir():
                sources.extend(p for p in folder.rglob('*') if p.is_file() and not p.is_symlink())
    manifest = []
    with zipfile.ZipFile(pending, 'x', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for source in sorted(set(sources)):
            # 按打开时的长度取快照，后台继续追加不会让这个备份无限增长。
            name_in_zip = source.relative_to(rel_base).as_posix()
            manifest.append(_append_file(archive, source, name_in_zip))
        for root in roots:
            index = root / 'history' / 'history.sqlite3'
            if not index.is_file():
                continue
            fd, temp = tempfile.mkstemp(suffix='.sqlite3', dir=output)
            os.close(fd)
            snapshot = Path(temp)
            original = copy = None
            try:
                original = sqlite3.connect(index.as_uri() + '?mode=ro', uri=True)
                copy = sqlite3.connect(snapshot)
                original.backup(copy)
                copy.close()
                copy = None
                manifest.append(_append_file(archive, snapshot, index.relative_to(rel_base).as_posix()))
            finally:
                if original is not None:
                    original.close()
                if copy is not None:
                    copy.close()
                snapshot.unlink(missing_ok=True)
        archive.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2))
    with zipfile.ZipFile(pending) as archive:
        bad = archive.testzip()
        if bad:
            raise OSError(f'备份校验失败：{bad}')
    pending.rename(target)
    return {'archive': str(target), 'files': len(manifest), 'source_bytes': sum(f['bytes'] for f in manifest), 'archive_bytes': target.stat().st_size}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    print(json.dumps(archive_history(args.base, args.output), ensure_ascii=False, indent=2))
