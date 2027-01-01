import React from 'react';
import {
  AlertTriangle,
  BookOpen,
  Copy,
  Eraser,
  FolderOpen,
  Mic,
  RefreshCw,
  Settings as SettingsIcon,
  Sliders,
} from 'lucide-react';
import { callApi, fmtClock, fmtDuration, fmtMoney } from '../bridge';
import type { OverviewData, PageId } from '../types';

export function OverviewPage({
  overview,
  interim,
  onNavigate,
  onToast,
}: {
  overview: OverviewData;
  interim: string;
  onNavigate: (page: PageId) => void;
  onToast: (msg: string) => void;
}) {
  const { status, today, month } = overview;
  const micPct = Math.min(100, Math.round(overview.mic_level * 100));
  const freeRem = Math.max(0, overview.aliyun_free_seconds - overview.total_audio_seconds);

  const copy = async (text: string) => {
    const res = await callApi('copy_text', text);
    if (res.ok) onToast('已复制到剪贴板');
  };

  return (
    <div className="page-container">
      <div className="page-header">
        <div>
          <h1 className="page-title">概览</h1>
          <p className="page-desc">
            {overview.model} · 热键：{overview.hotkeys}
          </p>
        </div>
        <button type="button" className="btn btn-sm" onClick={() => onNavigate('settings')}>
          <SettingsIcon size={14} /> 调整设置
        </button>
      </div>

      {overview.conflicts.length > 0 && (
        <div className="alert-banner">
          <AlertTriangle size={16} style={{ color: 'var(--warn)', flexShrink: 0, marginTop: 2 }} />
          <div>
            检测到另一个 CapsWriter 客户端正在运行（{overview.conflicts.join('，')}），会与当前程序争抢同一个快捷键导致文字输入两遍，建议先关闭旧版。
          </div>
        </div>
      )}

      {overview.last_error && (
        <div className="alert-banner error">
          <AlertTriangle size={16} style={{ color: 'var(--bad)', flexShrink: 0, marginTop: 2 }} />
          <div>{overview.last_error}</div>
        </div>
      )}

      <div className="hero-status">
        <div className="hero-status-left">
          <span className={`status-dot ${status.level}`} style={{ marginTop: 8, width: 10, height: 10 }} />
          <div style={{ minWidth: 0, flex: 1 }}>
            <h2 className="hero-status-title">{status.title}</h2>
            <p className="hero-status-detail">
              {overview.recording && interim ? interim : (status.detail || '语音识别就绪')}
            </p>
            <div className="mic-meter-wrap">
              <Mic size={14} style={{ color: overview.mic_ok ? 'var(--muted)' : 'var(--bad)' }} />
              <div className="meter-track" aria-label="麦克风音量">
                <div
                  className={`meter-fill${overview.recording ? ' ok' : ''}`}
                  style={{ width: `${micPct}%` }}
                />
              </div>
              <span style={{ fontSize: 12, color: 'var(--muted)', minWidth: 32, textAlign: 'right' }}>
                {micPct}%
              </span>
            </div>
          </div>
        </div>

        <div className="toolbar-group">
          {!overview.key_ok || overview.auth_failed ? (
            <button type="button" className="btn btn-primary" onClick={() => onNavigate('settings')}>
              配置 API Key
            </button>
          ) : !overview.mic_ok ? (
            <button
              type="button"
              className="btn btn-primary"
              onClick={async () => {
                await callApi('reopen_audio');
                onToast('正在重新打开音频设备…');
              }}
            >
              <RefreshCw size={14} /> 重开音频设备
            </button>
          ) : null}
        </div>
      </div>

      <div className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">今日听写</div>
          <div className="kpi-value">{today.ok} 次</div>
          <div className="kpi-hint">
            音频 {fmtDuration(today.audio_seconds)} · 估算 {fmtMoney(today.cost_usd)}
          </div>
        </div>

        <div className="kpi-card">
          <div className="kpi-label">本月预估费用</div>
          <div className="kpi-value">{fmtMoney(month.projection_usd)}</div>
          <div className="kpi-hint">
            已花 {fmtMoney(month.cost_usd)} · {month.ok} 次
          </div>
        </div>

        <div className="kpi-card">
          <div className="kpi-label">
            {overview.provider === 'aliyun' && overview.aliyun_free_seconds > 0 ? '免费额度剩余' : '本月音频时长'}
          </div>
          <div className="kpi-value">
            {overview.provider === 'aliyun' && overview.aliyun_free_seconds > 0
              ? fmtDuration(freeRem)
              : fmtDuration(month.audio_seconds)}
          </div>
          <div className="kpi-hint">
            {overview.provider === 'aliyun' && overview.aliyun_free_seconds > 0
              ? `已用 ${fmtDuration(overview.total_audio_seconds)} / ${fmtDuration(overview.aliyun_free_seconds)}`
              : `累计 ${fmtDuration(overview.total_audio_seconds)}`}
          </div>
        </div>
      </div>

      <div className="action-strip">
        <button type="button" className="btn btn-sm" onClick={() => callApi('open_diary')}>
          <BookOpen size={14} /> 打开今日日记
        </button>
        <button type="button" className="btn btn-sm" onClick={() => callApi('open_hotwords')}>
          <Sliders size={14} /> 编辑 hot.txt
        </button>
        <button
          type="button"
          className="btn btn-sm"
          onClick={async () => {
            await callApi('reopen_audio');
            onToast('已请求重开音频设备');
          }}
        >
          <RefreshCw size={14} /> 重开音频设备
        </button>
        <button
          type="button"
          className="btn btn-sm"
          onClick={async () => {
            const r = await callApi('clear_llm_memory');
            onToast(r.ok ? '已清除 LLM 对话记忆' : (r.error || '操作未生效'));
          }}
        >
          <Eraser size={14} /> 清除 LLM 记忆
        </button>
        <button type="button" className="btn btn-sm" onClick={() => callApi('open_data_dir')}>
          <FolderOpen size={14} /> 打开数据目录
        </button>
      </div>

      <h2 className="section-heading">最近识别</h2>
      <div className="card" style={{ padding: 0, overflow: 'hidden' }}>
        {overview.recent_results.length === 0 ? (
          <div className="empty-state">
            本次启动还没有听写记录。按住 <strong>{overview.hotkeys}</strong> 说话即可实时看到结果，或前往「历史」页查看过往归档。
          </div>
        ) : (
          <table className="data-table">
            <thead>
              <tr>
                <th style={{ width: 88 }}>时间</th>
                <th>内容</th>
                <th style={{ width: 110 }}>耗时</th>
                <th style={{ width: 76 }}>操作</th>
              </tr>
            </thead>
            <tbody>
              {overview.recent_results.map((item) => (
                <tr key={item.id}>
                  <td style={{ color: 'var(--muted)' }}>{fmtClock(item.ts)}</td>
                  <td style={{ userSelect: 'text' }}>{item.text}</td>
                  <td style={{ color: 'var(--muted)' }}>
                    {item.duration.toFixed(1)}s / {item.latency.toFixed(2)}s
                  </td>
                  <td>
                    <button type="button" className="btn btn-subtle btn-sm" onClick={() => copy(item.text)}>
                      <Copy size={13} /> 复制
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
