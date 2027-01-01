import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  ChevronLeft,
  ChevronRight,
  Copy,
  Loader2,
  Play,
  RotateCcw,
  Search,
  X,
} from 'lucide-react';
import { callApi, fmtDuration, fmtTime } from '../bridge';
import type { HistoryItem, HistoryPageData } from '../types';

const PAGE_SIZE = 50;

const STATUS_META: Record<string, { label: string; cls: string }> = {
  ok: { label: '成功', cls: 'ok' },
  failed: { label: '失败', cls: 'bad' },
  empty: { label: '无结果', cls: 'warn' },
  audio: { label: '仅录音', cls: 'muted' },
};

export function HistoryPage({
  refreshTick,
  onToast,
}: {
  refreshTick: number;
  onToast: (msg: string) => void;
}) {
  const [query, setQuery] = useState('');
  const [appliedQuery, setAppliedQuery] = useState('');
  const [page, setPage] = useState(1);
  const [data, setData] = useState<HistoryPageData>({
    ok: true,
    query: '',
    page: 1,
    page_size: PAGE_SIZE,
    total: 0,
    items: [],
  });
  const [loading, setLoading] = useState(false);
  const [selectedId, setSelectedId] = useState<string>('');
  const [retryingIds, setRetryingIds] = useState<Record<string, boolean>>({});
  const [silentConfirm, setSilentConfirm] = useState<{ id: string; message: string } | null>(null);
  const dlgRef = useRef<HTMLDialogElement>(null);

  const load = useCallback(async (q: string, p: number) => {
    setLoading(true);
    try {
      const res = await callApi('query_history', q, p, PAGE_SIZE);
      if (res && res.ok) {
        setData(res);
        setSelectedId((prev) => {
          if (prev && res.items.some((i) => i.id === prev)) return prev;
          return res.items[0]?.id ?? '';
        });
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load(appliedQuery, page);
  }, [appliedQuery, page, refreshTick, load]);

  useEffect(() => {
    const dlg = dlgRef.current;
    if (!dlg) return;
    if (silentConfirm && !dlg.open) dlg.showModal();
    else if (!silentConfirm && dlg.open) dlg.close();
  }, [silentConfirm]);

  const selected: HistoryItem | undefined = data.items.find((i) => i.id === selectedId);
  const totalPages = Math.max(1, Math.ceil(data.total / PAGE_SIZE));

  const doSearch = (e: React.FormEvent) => {
    e.preventDefault();
    setPage(1);
    setAppliedQuery(query.trim());
  };

  const resetSearch = () => {
    setQuery('');
    setPage(1);
    setAppliedQuery('');
  };

  const handleRetry = async (item: HistoryItem, forceSilence = false) => {
    if (retryingIds[item.id]) return;
    setRetryingIds((prev) => ({ ...prev, [item.id]: true }));
    try {
      const res = await callApi('retry_history_record', item.id, forceSilence);
      if (res.status === 'needs_confirm_silent') {
        setSilentConfirm({ id: item.id, message: res.message });
      } else if (res.ok) {
        onToast(res.message || '已重新识别并复制到剪贴板');
        await load(appliedQuery, page);
      } else {
        onToast(res.message || '重新识别失败');
      }
    } finally {
      setRetryingIds((prev) => {
        const next = { ...prev };
        delete next[item.id];
        return next;
      });
    }
  };

  const openAudio = async (path: string) => {
    const res = await callApi('open_audio_file', path);
    if (!res.ok) onToast(res.error || '无法打开录音文件');
  };

  const copy = async (text: string) => {
    const res = await callApi('copy_text', text);
    if (res.ok) onToast('已复制到剪贴板');
  };

  return (
    <div className="page-container">
      <div className="page-header">
        <div>
          <h1 className="page-title">历史记录</h1>
          <p className="page-desc">
            永久保存听写文本与本地录音，共 {data.total.toLocaleString()} 条；识别失败或断网可随时用本地录音一键重跑。
          </p>
        </div>
      </div>

      <form className="toolbar" onSubmit={doSearch}>
        <div className="toolbar-group" style={{ flex: 1 }}>
          <input
            type="text"
            className="field-input"
            style={{ flex: 1, maxWidth: 380 }}
            placeholder="搜索原文或最终输出…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          <button type="submit" className="btn btn-primary btn-sm">
            <Search size={14} /> 搜索
          </button>
          {appliedQuery && (
            <button type="button" className="btn btn-sm" onClick={resetSearch}>
              <X size={14} /> 清除
            </button>
          )}
        </div>
        <div className="toolbar-group">
          <button
            type="button"
            className="btn btn-sm"
            disabled={page <= 1 || loading}
            onClick={() => setPage((p) => Math.max(1, p - 1))}
          >
            <ChevronLeft size={14} /> 上一页
          </button>
          <span style={{ fontSize: 12.5, color: 'var(--muted)', fontVariantNumeric: 'tabular-nums' }}>
            第 {page} / {totalPages} 页
          </span>
          <button
            type="button"
            className="btn btn-sm"
            disabled={page >= totalPages || loading}
            onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
          >
            下一页 <ChevronRight size={14} />
          </button>
        </div>
      </form>

      <div className="history-split">
        <div className="card" style={{ padding: 0, overflow: 'hidden' }}>
          {data.items.length === 0 ? (
            <div className="empty-state">
              {loading ? '正在加载…' : appliedQuery ? '没有匹配的历史记录' : '暂无历史记录'}
            </div>
          ) : (
            <table className="data-table">
              <thead>
                <tr>
                  <th style={{ width: 148 }}>时间</th>
                  <th style={{ width: 68 }}>状态</th>
                  <th>识别内容</th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((item) => {
                  const st = STATUS_META[item.status] || { label: item.status, cls: 'muted' };
                  const display = item.output_text || item.text || item.raw_text || '（无文字）';
                  return (
                    <tr
                      key={item.id}
                      className={item.id === selectedId ? 'selected' : ''}
                      style={{ cursor: 'pointer' }}
                      onClick={() => setSelectedId(item.id)}
                    >
                      <td style={{ fontSize: 12.5 }}>{fmtTime(item.ts)}</td>
                      <td>
                        <span className={`status-cell ${st.cls}`}>{st.label}</span>
                      </td>
                      <td
                        style={{
                          maxWidth: 320,
                          overflow: 'hidden',
                          textOverflow: 'ellipsis',
                          whiteSpace: 'nowrap',
                        }}
                      >
                        {display}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>

        <div className="detail-box">
          {!selected ? (
            <div className="empty-state" style={{ padding: 20 }}>点击左侧条目查看详情与操作</div>
          ) : (
            <>
              <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, alignItems: 'center' }}>
                <strong style={{ fontSize: 14 }}>{fmtTime(selected.ts)}</strong>
                <span style={{ fontSize: 12, color: 'var(--muted)' }}>
                  {selected.backend || '历史导入'}
                  {selected.duration > 0 ? ` · ${fmtDuration(selected.duration)}` : ''}
                </span>
              </div>

              <div className="action-strip" style={{ marginTop: 12 }}>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => copy(selected.output_text || selected.text)}
                >
                  <Copy size={13} /> 复制结果
                </button>
                {selected.has_audio && (
                  <>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => openAudio(selected.audio)}
                    >
                      <Play size={13} /> 播放录音
                    </button>
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      disabled={Boolean(retryingIds[selected.id] || selected.retrying)}
                      onClick={() => handleRetry(selected, false)}
                    >
                      {retryingIds[selected.id] || selected.retrying ? (
                        <><Loader2 size={13} className="spin" /> 识别中…</>
                      ) : (
                        <><RotateCcw size={13} /> 重新识别</>
                      )}
                    </button>
                  </>
                )}
              </div>

              <div style={{ marginTop: 14 }}>
                <div className="kpi-label">最终输出</div>
                <div className="detail-text">{selected.output_text || selected.text || '（空）'}</div>
              </div>

              {selected.raw_text && selected.raw_text !== (selected.output_text || selected.text) && (
                <div style={{ marginTop: 12 }}>
                  <div className="kpi-label">原始识别（后处理前）</div>
                  <div className="detail-text">{selected.raw_text}</div>
                </div>
              )}
            </>
          )}
        </div>
      </div>

      <dialog ref={dlgRef} className="app-dialog" onCancel={() => setSilentConfirm(null)}>
        <div className="dialog-inner">
          <h3 className="dialog-title">录音疑似静音</h3>
          <p style={{ margin: 0, color: 'var(--muted)' }}>{silentConfirm?.message}</p>
          <div className="dialog-actions">
            <button type="button" className="btn" onClick={() => setSilentConfirm(null)}>取消</button>
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => {
                const target = data.items.find((i) => i.id === silentConfirm?.id);
                setSilentConfirm(null);
                if (target) handleRetry(target, true);
              }}
            >
              仍然重新识别
            </button>
          </div>
        </div>
      </dialog>
    </div>
  );
}
