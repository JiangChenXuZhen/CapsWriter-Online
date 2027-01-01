import React, { useRef, useState } from 'react';
import { ExternalLink, Trash2 } from 'lucide-react';
import { callApi, fmtDuration, fmtMoney } from '../bridge';
import type { UsageData } from '../types';

function GaugeBar({ label, value, limit, valueText }: { label: string; value: number; limit: number; valueText: string }) {
  const frac = limit > 0 ? Math.min(1, value / limit) : 0;
  const cls = frac >= 1 ? 'bad' : frac >= 0.7 ? 'warn' : 'ok';
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 13 }}>
        <span>{label}</span>
        <span style={{ color: 'var(--muted)', fontVariantNumeric: 'tabular-nums' }}>{valueText}</span>
      </div>
      <div className="meter-track" style={{ height: 8 }}>
        <div className={`meter-fill ${cls}`} style={{ width: `${Math.round(frac * 100)}%` }} />
      </div>
    </div>
  );
}

function DailyBarChart({ rows }: { rows: UsageData['daily_14'] }) {
  const [hovered, setHovered] = useState<number | null>(null);
  if (rows.length === 0) {
    return <div className="empty-state" style={{ padding: 24 }}>近 14 天暂无用量数据</div>;
  }
  const peakRaw = Math.max(...rows.map((r) => r.sync_min + r.live_min), 0.1);
  const niceSteps = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000];
  const peak = niceSteps.find((st) => peakRaw <= st) ?? Math.ceil(peakRaw);

  const W = 760;
  const H = 190;
  const padL = 42;
  const padR = 12;
  const padT = 18;
  const padB = 28;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const slot = plotW / rows.length;
  const barW = Math.max(8, Math.min(28, slot * 0.56));

  return (
    <div style={{ position: 'relative' }}>
      <svg viewBox={`0 0 ${W} ${H}`} style={{ width: '100%', height: 200, display: 'block' }} role="img" aria-label="近 14 天音频时长柱状图">
        {[0, 0.5, 1].map((frac) => {
          const y = padT + plotH * (1 - frac);
          return (
            <g key={frac}>
              <line x1={padL} y1={y} x2={W - padR} y2={y} stroke="var(--track)" strokeWidth="1" />
              <text x={padL - 8} y={y + 4} textAnchor="end" fontSize="11" fill="var(--muted)">
                {(peak * frac).toFixed(peak < 5 ? 1 : 0)}
              </text>
            </g>
          );
        })}

        {rows.map((row, idx) => {
          const cx = padL + slot * (idx + 0.5);
          const syncH = row.sync_min > 0 ? Math.max(2, (row.sync_min / peak) * plotH) : 0;
          const liveH = row.live_min > 0 ? Math.max(2, (row.live_min / peak) * plotH) : 0;
          const total = row.sync_min + row.live_min;
          const ySync = padT + plotH - syncH;
          const yLive = ySync - liveH;
          return (
            <g
              key={row.iso}
              onMouseEnter={() => setHovered(idx)}
              onMouseLeave={() => setHovered(null)}
              style={{ cursor: 'default' }}
            >
              <rect
                x={cx - slot / 2}
                y={padT}
                width={slot}
                height={plotH}
                fill={hovered === idx ? 'var(--surface-hover)' : 'transparent'}
                rx="4"
              />
              {syncH > 0 && (
                <rect x={cx - barW / 2} y={ySync} width={barW} height={syncH} rx="3" fill="var(--accent)" />
              )}
              {liveH > 0 && (
                <rect x={cx - barW / 2} y={yLive} width={barW} height={liveH} rx="3" fill="var(--accent2)" />
              )}
              {total > 0 && (
                <text x={cx} y={Math.max(12, yLive - 5)} textAnchor="middle" fontSize="10.5" fill="var(--muted)">
                  {total.toFixed(1)}
                </text>
              )}
              {(rows.length <= 8 || idx % 2 === (rows.length - 1) % 2) && (
                <text x={cx} y={H - 8} textAnchor="middle" fontSize="11" fill="var(--muted)">
                  {row.label}
                </text>
              )}
            </g>
          );
        })}
      </svg>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 12, color: 'var(--muted)', marginTop: 4 }}>
        <div style={{ display: 'flex', gap: 16 }}>
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
            <span style={{ width: 10, height: 10, borderRadius: 2, background: 'var(--accent2)' }} /> Live 流式（分钟）
          </span>
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
            <span style={{ width: 10, height: 10, borderRadius: 2, background: 'var(--accent)' }} /> 整段识别（分钟）
          </span>
        </div>
        {hovered !== null && rows[hovered] && (
          <span>
            {rows[hovered].iso}：Live {rows[hovered].live_min.toFixed(1)} 分 / 整段 {rows[hovered].sync_min.toFixed(1)} 分
          </span>
        )}
      </div>
    </div>
  );
}

export function UsagePage({
  usage,
  onUsageUpdated,
  onToast,
}: {
  usage: UsageData;
  onUsageUpdated: (next: UsageData) => void;
  onToast: (msg: string) => void;
}) {
  const dlgRef = useRef<HTMLDialogElement>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const isAliyun = usage.provider === 'aliyun';
  const who = isAliyun ? '阿里云百炼' : 'Google Gemini';

  const openConfirm = () => {
    setConfirmOpen(true);
    dlgRef.current?.showModal();
  };
  const closeConfirm = () => {
    setConfirmOpen(false);
    dlgRef.current?.close();
  };

  const clearStats = async () => {
    const res = await callApi('clear_usage');
    closeConfirm();
    if (res.ok && res.usage) {
      onUsageUpdated(res.usage);
      onToast(`已归档并重置 ${who} 本机统计`);
    } else {
      onToast(res.error || '清空失败');
    }
  };

  return (
    <div className="page-container">
      <div className="page-header">
        <div>
          <h1 className="page-title">额度与用量</h1>
          <p className="page-desc">
            当前服务：{who}（{usage.model}）· 估算单价约 ${(usage.price_per_minute_live).toFixed(4)} / 音频分钟（本机流水，账单以官网为准）
          </p>
        </div>
        <div className="toolbar-group">
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => callApi('open_console_url', usage.provider, usage.region)}
          >
            <ExternalLink size={14} /> 打开官方控制台
          </button>
          <button type="button" className="btn btn-danger btn-sm" onClick={openConfirm}>
            <Trash2 size={14} /> 清空统计
          </button>
        </div>
      </div>

      <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
        {isAliyun ? (
          <>
            <GaugeBar
              label={usage.limits.aliyun_free_seconds > 0 ? '免费额度使用进度' : '累计识别音频'}
              value={usage.total.audio_seconds}
              limit={usage.limits.aliyun_free_seconds}
              valueText={
                usage.limits.aliyun_free_seconds > 0
                  ? `已用 ${fmtDuration(usage.total.audio_seconds)} / ${fmtDuration(usage.limits.aliyun_free_seconds)}`
                  : `累计 ${fmtDuration(usage.total.audio_seconds)}（可在设置页填入免费秒数）`
              }
            />
            <div style={{ fontSize: 13, color: usage.window.cooldown > 0 ? 'var(--warn)' : 'var(--muted)' }}>
              {usage.window.cooldown > 0
                ? `限流退避中，约 ${usage.window.cooldown.toFixed(0)} 秒后恢复`
                : '当前未被限流'}
            </div>
          </>
        ) : (
          <>
            <GaugeBar
              label="近 60 秒请求数（RPM）"
              value={usage.window.requests}
              limit={usage.limits.quota_rpm}
              valueText={`${usage.window.requests} / ${usage.limits.quota_rpm} 次`}
            />
            <GaugeBar
              label="近 60 秒输入 Token（TPM）"
              value={usage.window.input_tokens}
              limit={usage.limits.quota_tpm}
              valueText={`${usage.window.input_tokens.toLocaleString()} / ${usage.limits.quota_tpm.toLocaleString()}`}
            />
            {usage.window.limit_text && (
              <div style={{ fontSize: 12.5, color: 'var(--muted)' }}>云端报告限额：{usage.window.limit_text}</div>
            )}
          </>
        )}

        {usage.limits.monthly_budget_usd > 0 && (
          <GaugeBar
            label="本月估算预算"
            value={usage.month.cost_usd}
            limit={usage.limits.monthly_budget_usd}
            valueText={`${fmtMoney(usage.month.cost_usd)} / ${fmtMoney(usage.limits.monthly_budget_usd)}`}
          />
        )}
      </div>

      <h2 className="section-heading">汇总统计</h2>
      <div className="card" style={{ padding: 0, overflow: 'hidden' }}>
        <table className="data-table">
          <thead>
            <tr>
              <th>周期</th>
              <th>成功次数</th>
              <th>音频时长</th>
              {!isAliyun && <th>输入 Token</th>}
              <th>失败 / 限流</th>
              <th>估算费用</th>
            </tr>
          </thead>
          <tbody>
            {[
              { name: '今日', row: usage.today },
              { name: '本月', row: usage.month },
              { name: '累计', row: usage.total },
            ].map(({ name, row }) => (
              <tr key={name}>
                <td><strong>{name}</strong></td>
                <td>{row.ok.toLocaleString()}</td>
                <td>{fmtDuration(row.audio_seconds)}</td>
                {!isAliyun && <td>{row.input_tokens.toLocaleString()}</td>}
                <td style={{ color: row.failed > 0 ? 'var(--warn)' : 'var(--muted)' }}>
                  {row.failed} / {row.rate_limited}
                </td>
                <td>{fmtMoney(row.cost_usd)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <h2 className="section-heading">近 14 天音频时长</h2>
      <div className="card">
        <DailyBarChart rows={usage.daily_14} />
      </div>

      <dialog ref={dlgRef} className="app-dialog" onCancel={closeConfirm}>
        <div className="dialog-inner">
          <h3 className="dialog-title">清空 {who} 统计</h3>
          <p style={{ margin: 0, color: 'var(--muted)' }}>
            清空前会自动把原始记录 gzip 归档到 <code>usage/archive/</code>，不影响云端真实账单，也不会动另一个服务商的统计。
          </p>
          <div className="dialog-actions">
            <button type="button" className="btn" onClick={closeConfirm}>取消</button>
            <button type="button" className="btn btn-primary" disabled={!confirmOpen} onClick={clearStats}>
              确认清空
            </button>
          </div>
        </div>
      </dialog>
    </div>
  );
}
