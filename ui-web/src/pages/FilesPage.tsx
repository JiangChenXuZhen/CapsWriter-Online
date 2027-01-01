import React, { useState } from 'react';
import { FileAudio, FolderOpen, Plus, Trash2 } from 'lucide-react';
import { callApi } from '../bridge';
import type { FileJob } from '../types';

export function FilesPage({
  jobs,
  onJobsChange,
  onToast,
}: {
  jobs: FileJob[];
  onJobsChange: (next: FileJob[]) => void;
  onToast: (msg: string) => void;
}) {
  const [busy, setBusy] = useState(false);

  const pickAndStart = async () => {
    setBusy(true);
    try {
      const picked = await callApi('pick_media_files');
      if (!picked.ok) {
        if (picked.error) onToast(picked.error);
        return;
      }
      if (!picked.paths || picked.paths.length === 0) return;
      const started = await callApi('start_file_transcribe', picked.paths);
      if (started.jobs) onJobsChange(started.jobs);
      if (started.ok) onToast(`已加入 ${picked.paths.length} 个转录任务`);
      else onToast(started.error || '提交任务失败');
    } finally {
      setBusy(false);
    }
  };

  const clearFinished = async () => {
    const res = await callApi('clear_finished_files');
    if (res.jobs) onJobsChange(res.jobs);
  };

  const reveal = async (path: string) => {
    const res = await callApi('reveal_in_explorer', path);
    if (!res.ok) onToast(res.error || '文件不存在');
  };

  const stageCls = (stage: string) =>
    stage === 'done' ? 'ok' : stage === 'failed' ? 'bad' : stage === 'queued' ? 'muted' : 'warn';

  return (
    <div className="page-container">
      <div className="page-header">
        <div>
          <h1 className="page-title">文件转录</h1>
          <p className="page-desc">
            批量把音视频转成同目录的 .srt 字幕、.txt 文本与 .json 词级时间戳（需已安装 FFmpeg），长音频自动分块。
          </p>
        </div>
        <div className="toolbar-group">
          <button type="button" className="btn btn-primary" disabled={busy} onClick={pickAndStart}>
            <Plus size={15} /> 添加音视频文件…
          </button>
          <button
            type="button"
            className="btn"
            disabled={!jobs.some((j) => j.stage === 'done' || j.stage === 'failed')}
            onClick={clearFinished}
          >
            <Trash2 size={14} /> 清除已结束
          </button>
        </div>
      </div>

      <div className="card" style={{ padding: 0, overflow: 'hidden' }}>
        {jobs.length === 0 ? (
          <div className="empty-state" style={{ padding: '48px 20px' }}>
            <FileAudio size={34} style={{ color: 'var(--muted)', marginBottom: 10 }} />
            <div>点击右上角「添加音视频文件…」，或直接把文件拖到 CapsWriter-Online.exe 图标上即可开始转录。</div>
          </div>
        ) : (
          <table className="data-table">
            <thead>
              <tr>
                <th>文件</th>
                <th style={{ width: 115 }}>状态</th>
                <th style={{ width: 120 }}>进度</th>
                <th>结果 / 说明</th>
                <th style={{ width: 92 }}>操作</th>
              </tr>
            </thead>
            <tbody>
              {jobs.map((job) => {
                const pct =
                  job.stage === 'done'
                    ? 100
                    : job.total > 0
                      ? Math.round((job.done / job.total) * 100)
                      : 0;
                return (
                  <tr key={job.path}>
                    <td title={job.path}><strong>{job.name}</strong></td>
                    <td>
                      <span className={`status-cell ${stageCls(job.stage)}`}>{job.stage_label}</span>
                    </td>
                    <td>
                      {job.total > 0 || job.stage === 'done' ? (
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                          <div className="meter-track">
                            <div
                              className={`meter-fill ${job.stage === 'done' ? 'ok' : ''}`}
                              style={{ width: `${pct}%` }}
                            />
                          </div>
                          <span style={{ fontSize: 11.5, color: 'var(--muted)' }}>{job.progress_text}</span>
                        </div>
                      ) : (
                        <span style={{ color: 'var(--muted)' }}>{job.progress_text || '—'}</span>
                      )}
                    </td>
                    <td style={{ color: job.stage === 'failed' ? 'var(--bad)' : 'var(--muted)' }}>
                      {job.result || '—'}
                    </td>
                    <td>
                      <button type="button" className="btn btn-subtle btn-sm" onClick={() => reveal(job.path)}>
                        <FolderOpen size={13} /> 定位
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
