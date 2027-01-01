import React, { useEffect, useRef, useState } from 'react';
import { Copy, FolderOpen, Trash2 } from 'lucide-react';
import { callApi } from '../bridge';
import { SelectMenu, ToggleSwitch } from '../components/Controls';
import type { LogEntry } from '../types';

const LEVEL_OPTIONS = [
  { value: 'INFO', label: '信息及以上（INFO）' },
  { value: 'WARNING', label: '警告及以上（WARNING）' },
  { value: 'ERROR', label: '仅错误（ERROR）' },
  { value: 'DEBUG', label: '全部含调试（DEBUG）' },
];
const LEVEL_NUM: Record<string, number> = { DEBUG: 10, INFO: 20, WARNING: 30, ERROR: 40 };

export function LogsPage({
  logs,
  onClearLogs,
  onToast,
}: {
  logs: LogEntry[];
  onClearLogs: () => void;
  onToast: (msg: string) => void;
}) {
  const [level, setLevel] = useState('INFO');
  const [keyword, setKeyword] = useState('');
  const [autoScroll, setAutoScroll] = useState(true);
  const viewerRef = useRef<HTMLDivElement>(null);

  const minNo = LEVEL_NUM[level] ?? 20;
  const q = keyword.trim().toLowerCase();
  const filtered = logs.filter(
    (line) => line.levelno >= minNo && (!q || line.text.toLowerCase().includes(q))
  );

  useEffect(() => {
    if (autoScroll && viewerRef.current) {
      viewerRef.current.scrollTop = viewerRef.current.scrollHeight;
    }
  }, [filtered.length, autoScroll]);

  const copyAll = async () => {
    const text = filtered.map((l) => l.text).join('\n');
    const res = await callApi('copy_text', text);
    if (res.ok) onToast(`已复制 ${filtered.length} 条日志`);
  };

  const clear = async () => {
    await callApi('clear_logs');
    onClearLogs();
    onToast('已清空当前日志视图');
  };

  const lineCls = (levelno: number) =>
    levelno >= 40 ? 'error' : levelno >= 30 ? 'warn' : levelno < 20 ? 'debug' : '';

  return (
    <div className="page-container">
      <div className="page-header">
        <div>
          <h1 className="page-title">运行日志</h1>
          <p className="page-desc">实时流式输出（所有 API Key 均已全局自动脱敏），便于排错。</p>
        </div>
        <button type="button" className="btn btn-sm" onClick={() => callApi('open_logs_dir')}>
          <FolderOpen size={14} /> 打开日志文件夹
        </button>
      </div>

      <div className="toolbar">
        <div className="toolbar-group">
          <SelectMenu value={level} options={LEVEL_OPTIONS} onChange={setLevel} ariaLabel="日志级别" width={190} />
          <input
            type="text"
            className="field-input"
            style={{ width: 200 }}
            placeholder="过滤关键词…"
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
          />
        </div>
        <div className="toolbar-group">
          <span style={{ fontSize: 12.5, color: 'var(--muted)' }}>自动滚底</span>
          <ToggleSwitch checked={autoScroll} onChange={setAutoScroll} label="自动滚动到底部" />
          <button type="button" className="btn btn-sm" onClick={copyAll}>
            <Copy size={14} /> 复制全部
          </button>
          <button type="button" className="btn btn-sm" onClick={clear}>
            <Trash2 size={14} /> 清空
          </button>
        </div>
      </div>

      <div ref={viewerRef} className="log-viewer scroll-region">
        {filtered.length === 0 ? (
          <div style={{ color: 'var(--muted)' }}>当前过滤条件下暂无日志。</div>
        ) : (
          filtered.map((item, idx) => (
            <div key={idx} className={`log-line ${lineCls(item.levelno)}`}>
              {item.text}
            </div>
          ))
        )}
      </div>
    </div>
  );
}
