# coding: utf-8
"""保存与迁移的真实边界：重启、分页、重复导入、旧文件不变及输出失败。"""

import gzip
import logging
import time
from pathlib import Path

from core.client.history import HistoryStore
from core.client.diary.diary_writer import DiaryWriter
from core.logger import TruncatingFileHandler


def test_history_survives_restart_and_pagination_without_deleting(tmp_path):
    store = HistoryStore(tmp_path)
    for n in range(205):
        store.add(f'历史 {n}', n, task_id=str(n))
    reopened = HistoryStore(tmp_path)
    total, first = reopened.search(limit=100)
    _, last = reopened.search(offset=200, limit=100)
    assert total == 205 and len(first) == 100 and len(last) == 5
    assert first[0]['text'] == '历史 204'
    assert last[-1]['text'] == '历史 0'
    assert reopened.search('历史 101')[0] == 1


def test_import_legacy_keeps_original_files_and_handles_parentheses(tmp_path):
    month = tmp_path / 'dist' / 'CapsWriter-Online' / '2026' / '10'
    month.mkdir(parents=True)
    audio = month / 'assets' / '(20261028-120000)原录音 (test).mp3'
    audio.parent.mkdir()
    audio.write_bytes(b'original recording')
    diary = month / '28.md'
    diary.write_text('[12:00:00](assets/(20261028-120000)原录音%20(test).mp3) 原识别内容（测试）\n\n12:01:00 没有录音也保留\n', encoding='utf-8')
    original = {p: p.read_bytes() for p in (audio, diary)}
    store = HistoryStore(tmp_path)
    assert store.import_legacy() == 2
    assert store.import_legacy() == 0
    _, rows = store.search('原识别')
    assert rows[0]['audio'] == str(audio.resolve())
    assert all(p.read_bytes() == data for p, data in original.items())


def test_import_orphan_audio_and_ignore_incomplete_encoding(tmp_path):
    folder = tmp_path / '2026' / '11' / 'assets'
    folder.mkdir(parents=True)
    (folder / '(20261103-120000)[识别失败].wav').write_bytes(b'raw')
    (folder / '(20261103-120000)pending.encoding.opus').write_bytes(b'partial')
    store = HistoryStore(tmp_path)
    assert store.import_legacy() == 1
    assert store.search()[1][0]['status'] == 'failed'


def test_legacy_root_relative_links_are_repaired_and_duplicate_index_is_merged(tmp_path):
    from datetime import datetime
    month = tmp_path / '2026' / '11'
    audio = month / 'assets' / '(20261103-120000)录音.mp3'
    audio.parent.mkdir(parents=True)
    audio.write_bytes(b'original')
    link = '2026/11/assets/' + audio.name
    diary = month / '03.md'
    content = f'[12:00:00]({link}) 完整识别\n第二行文字\n\n'
    diary.write_text(content, encoding='utf-8')
    store = HistoryStore(tmp_path)
    stamp = datetime(2026, 11, 3, 12).timestamp()
    store.add('完整识别\n第二行文字', stamp, month / link)
    store.add('录音', stamp, audio, status='audio')
    store.import_legacy()
    total, rows = store.search()
    assert total == 1
    assert rows[0]['text'] == '完整识别\n第二行文字'
    assert rows[0]['audio'] == str(audio.resolve())
    assert diary.read_text(encoding='utf-8') == content


def test_rich_record_replaces_audio_only_import_and_survives_rescan(tmp_path):
    store = HistoryStore(tmp_path)
    audio = tmp_path / 'test.opus'
    store.add('随机名', 1, audio, status='audio')
    store.add('正文 100%_完成', 1, audio, task_id='task', raw_text='原始识别', backend='aliyun-live')
    store.update_output('task', '最终输出')
    store.add('不应该覆盖', 1, audio)
    assert store.search('100%_')[0] == 1
    total, rows = store.search('最终输出')
    assert total == 1 and rows[0]['raw_text'] == '原始识别'
    assert store.search('%不存在')[0] == 0


def test_diary_keeps_text_without_audio_and_is_still_readable(tmp_path):
    writer = DiaryWriter(tmp_path)
    path = writer.write('永久记录', time.time(), task_id='t', raw_text='原始文字')
    assert '永久记录' in path.read_text(encoding='utf-8')
    assert HistoryStore(tmp_path).search('原始文字')[0] == 1


def test_text_only_record_is_not_duplicated_when_diary_is_reimported(tmp_path):
    writer = DiaryWriter(tmp_path)
    stamp = time.time()
    writer.write('同一秒相同的两句话', stamp, task_id='first')
    writer.write('同一秒相同的两句话', stamp + 0.01, task_id='second')
    writer.history.import_legacy()
    writer.history.import_legacy()
    total, rows = writer.history.search()
    assert total == 2
    assert {row['task_id'] for row in rows} == {'first', 'second'}


def test_diary_still_saves_when_the_index_is_unavailable(tmp_path, monkeypatch):
    import sqlite3
    writer = DiaryWriter(tmp_path)
    def locked(*args, **kwargs):
        raise sqlite3.OperationalError('database is locked')
    monkeypatch.setattr(writer.history, 'add', locked)
    path = writer.write('数据库不可用也保留原文', time.time(), task_id='locked')
    assert '数据库不可用也保留原文' in path.read_text(encoding='utf-8')


def test_log_rotation_archives_every_line_losslessly(tmp_path):
    path = tmp_path / 'client_latest.log'
    handler = TruncatingFileHandler(path, maxBytes=100, encoding='utf-8')
    log = logging.getLogger('history-rotation-test')
    log.setLevel(logging.INFO)
    log.addHandler(handler)
    try:
        for n in range(40):
            log.info('历史行-%03d-保存全部日志', n)
    finally:
        log.removeHandler(handler)
        handler.close()
    archived = list(tmp_path.glob('*.gz'))
    assert len(archived) > 1
    combined = path.read_text(encoding='utf-8') + ''.join(gzip.decompress(p.read_bytes()).decode('utf-8') for p in archived)
    for n in range(40):
        assert combined.count(f'历史行-{n:03d}-保存全部日志') == 1


def test_lossless_backup_includes_both_versions_without_touching_sources(tmp_path):
    import json
    import hashlib
    import zipfile
    from scripts.archive_history import archive_history
    paths = [tmp_path / '2026/11/03.md', tmp_path / 'dist/CapsWriter-Online/2026/10/assets/old.mp3']
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'original bytes')
    (tmp_path / '.env').write_text('SECRET=not-for-backup')
    result = archive_history(tmp_path)
    assert result['files'] == 2
    with zipfile.ZipFile(result['archive']) as archive:
        assert '.env' not in archive.namelist()
        for item in json.loads(archive.read('manifest.json')):
            content = archive.read(item['path'])
            assert hashlib.sha256(content).hexdigest() == item['sha256']
            assert content == (tmp_path / item['path']).read_bytes() == b'original bytes'


def test_backup_keeps_a_consistent_history_database(tmp_path):
    import zipfile
    from scripts.archive_history import archive_history
    store = HistoryStore(tmp_path)
    store.add('正文', 1, task_id='backup', raw_text='原始识别')
    store.update_output('backup', '最终输出')
    result = archive_history(tmp_path)
    restored = tmp_path / 'restored'
    target = restored / 'history' / 'history.sqlite3'
    target.parent.mkdir(parents=True)
    with zipfile.ZipFile(result['archive']) as archive:
        target.write_bytes(archive.read('history/history.sqlite3'))
    assert HistoryStore(restored).search('最终输出')[1][0]['raw_text'] == '原始识别'


def test_backup_restores_audio_paths_into_the_new_folder(tmp_path):
    import zipfile
    from scripts.archive_history import archive_history
    original = tmp_path / 'original'
    audio = original / '2026' / '11' / 'assets' / 'record.opus'
    audio.parent.mkdir(parents=True)
    audio.write_bytes(b'fixture')
    writer = DiaryWriter(original)
    writer.write('原目录的识别', time.time(), audio, task_id='move-audio', raw_text='完整原文', output_text='最终结果')
    result = archive_history(original)
    restored = tmp_path / 'restored'
    with zipfile.ZipFile(result['archive']) as archive:
        archive.extractall(restored)
    store = HistoryStore(restored)
    store.import_legacy()
    total, rows = store.search('最终结果')
    assert total == 1 and rows[0]['raw_text'] == '完整原文'
    assert Path(rows[0]['audio']) == restored / audio.relative_to(original)
    assert Path(rows[0]['audio']).is_file() and audio.is_file()


def test_diary_alone_can_recover_original_text_and_output(tmp_path):
    import shutil
    original = tmp_path / 'original'
    writer = DiaryWriter(original)
    stamp = time.time()
    writer.write('纠错后的文字', stamp, task_id='from-diary', raw_text='纠错前原文', output_text='润色后结果')
    restored = tmp_path / 'restored'
    year = time.strftime('%Y', time.localtime(stamp))
    shutil.copytree(original / year, restored / year)
    store = HistoryStore(restored)
    store.import_legacy()
    total, rows = store.search('纠错前原文')
    assert total == 1 and rows[0]['output_text'] == '润色后结果'
    assert store.import_legacy() == 0


def test_llm_markdown_links_to_the_preserved_recording(tmp_path, monkeypatch):
    import re
    from urllib.parse import unquote
    from core.client.llm.llm_write_md import write_llm_md
    monkeypatch.chdir(tmp_path)
    stamp = time.time()
    folder = tmp_path / time.strftime('%Y/%m', time.localtime(stamp))
    audio = folder / 'assets' / '录音 #(1).opus'
    audio.parent.mkdir(parents=True)
    audio.write_bytes(b'original')
    write_llm_md('完整输入', '完整润色结果', '翻译/英文', stamp, audio)
    diary = next(folder.glob('*-翻译_英文.md'))
    text = diary.read_text(encoding='utf-8')
    link = re.search(r'^#### \[\d{2}:\d{2}:\d{2}\]\((.+)\)$', text, re.M)[1]
    assert (diary.parent / unquote(link)).resolve() == audio
    assert '完整输入' in text and '完整润色结果' in text
