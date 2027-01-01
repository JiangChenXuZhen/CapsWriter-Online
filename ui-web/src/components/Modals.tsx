import React, { useEffect, useRef, useState } from 'react';
import { ExternalLink, Eye, EyeOff, KeyRound, Sparkles } from 'lucide-react';
import { callApi } from '../bridge';
import type { SettingsData } from '../types';
import { SelectMenu } from './Controls';

export function ApiKeyModal({
  open,
  provider,
  region,
  onClose,
  onSaved,
}: {
  open: boolean;
  provider: string;
  region: string;
  onClose: () => void;
  onSaved: (message: string) => void;
}) {
  const dlgRef = useRef<HTMLDialogElement>(null);
  const [keyText, setKeyText] = useState('');
  const [showKey, setShowKey] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    const dlg = dlgRef.current;
    if (!dlg) return;
    if (open && !dlg.open) {
      setKeyText('');
      setShowKey(false);
      setError('');
      dlg.showModal();
    } else if (!open && dlg.open) {
      dlg.close();
    }
  }, [open]);

  const label = provider === 'gemini' ? 'Google Gemini' : '阿里云百炼';

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleaned = keyText.trim();
    if (!cleaned) {
      setError('请粘贴有效的 API Key');
      return;
    }
    setBusy(true);
    setError('');
    try {
      const res = await callApi('set_api_key', provider, cleaned);
      if (!res.ok) {
        setError(res.error || '保存失败');
      } else {
        setKeyText('');
        onSaved(`${label} API Key 已安全写入本机 .env`);
        onClose();
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <dialog ref={dlgRef} className="app-dialog" onCancel={onClose}>
      <form className="dialog-inner" onSubmit={submit}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <KeyRound size={18} style={{ color: 'var(--accent)' }} />
          <h3 className="dialog-title">设置 {label} API Key</h3>
        </div>
        <p className="page-desc" style={{ margin: 0 }}>
          Key 仅写入程序目录的 <code>.env</code>（仅本机权限），不会进入设置文件或日志。
        </p>
        <div style={{ display: 'flex', gap: 8 }}>
          <input
            type={showKey ? 'text' : 'password'}
            className="field-input"
            style={{ flex: 1 }}
            placeholder={`粘贴你的 ${label} API Key`}
            value={keyText}
            onChange={(e) => setKeyText(e.target.value)}
            autoFocus
          />
          <button
            type="button"
            className="btn"
            onClick={() => setShowKey((v) => !v)}
            aria-label={showKey ? '隐藏内容' : '显示内容'}
          >
            {showKey ? <EyeOff size={15} /> : <Eye size={15} />}
          </button>
        </div>
        <div>
          <button
            type="button"
            className="btn btn-subtle btn-sm"
            onClick={() => callApi('open_key_url', provider, region)}
          >
            <ExternalLink size={14} /> 去官网创建 {label} API Key
          </button>
        </div>
        {error && <div className="alert-banner error" style={{ margin: 0 }}>{error}</div>}
        <div className="dialog-actions">
          <button type="button" className="btn" onClick={onClose}>取消</button>
          <button type="submit" className="btn btn-primary" disabled={busy}>
            {busy ? '保存中…' : '保存'}
          </button>
        </div>
      </form>
    </dialog>
  );
}

export function OnboardingModal({
  open,
  settings,
  onClose,
  onComplete,
}: {
  open: boolean;
  settings: SettingsData;
  onClose: () => void;
  onComplete: () => void;
}) {
  const dlgRef = useRef<HTMLDialogElement>(null);
  const [step, setStep] = useState(1);
  const [provider, setProvider] = useState(settings.values.stt_provider || 'aliyun');
  const [region, setRegion] = useState(settings.values.aliyun_region || 'sg');
  const [keyText, setKeyText] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    const dlg = dlgRef.current;
    if (!dlg) return;
    if (open && !dlg.open) {
      setStep(1);
      setProvider(settings.values.stt_provider || 'aliyun');
      setRegion(settings.values.aliyun_region || 'sg');
      setKeyText('');
      setError('');
      dlg.showModal();
    } else if (!open && dlg.open) {
      dlg.close();
    }
  }, [open, settings]);

  const nextFromStep1 = async () => {
    setBusy(true);
    setError('');
    try {
      const res = await callApi('save_settings', {
        stt_provider: provider,
        aliyun_region: region,
      });
      if (!res.ok) {
        setError(res.error || '保存服务商失败');
        return;
      }
      setStep(2);
    } finally {
      setBusy(false);
    }
  };

  const saveStep2 = async () => {
    const cleaned = keyText.trim();
    if (!cleaned) {
      setError('请粘贴 API Key 后再继续');
      return;
    }
    setBusy(true);
    setError('');
    try {
      const res = await callApi('set_api_key', provider, cleaned);
      if (!res.ok) {
        setError(res.error || '保存 Key 失败');
        return;
      }
      setKeyText('');
      setStep(3);
    } finally {
      setBusy(false);
    }
  };

  return (
    <dialog ref={dlgRef} className="app-dialog" onCancel={onClose}>
      <div className="dialog-inner">
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <Sparkles size={18} style={{ color: 'var(--accent)' }} />
          <h3 className="dialog-title">
            {step === 1 ? '步骤 1/3 · 选择云端识别服务' : step === 2 ? '步骤 2/3 · 配置 API Key' : '步骤 3/3 · 准备就绪'}
          </h3>
        </div>

        {step === 1 && (
          <>
            <p className="page-desc" style={{ margin: 0 }}>
              推荐使用阿里云百炼（含低延迟 Fun-ASR 与高性价比 Qwen-Audio 4），也可随时切换 Google Gemini。
            </p>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
              <SelectMenu
                value={provider}
                options={settings.options.providers}
                onChange={setProvider}
                ariaLabel="选择识别服务"
                width={320}
              />
              {provider === 'aliyun' && (
                <SelectMenu
                  value={region}
                  options={settings.options.regions}
                  onChange={setRegion}
                  ariaLabel="选择地域"
                  width={320}
                />
              )}
            </div>
          </>
        )}

        {step === 2 && (
          <>
            <p className="page-desc" style={{ margin: 0 }}>
              先在官方控制台生成 API Key，再粘贴到下方。国际站与国内站 Key 不通用。
            </p>
            <div>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => callApi('open_key_url', provider, region)}
              >
                <ExternalLink size={14} /> 打开官方控制台创建 Key
              </button>
            </div>
            <input
              type="password"
              className="field-input"
              placeholder="在此粘贴 API Key"
              value={keyText}
              onChange={(e) => setKeyText(e.target.value)}
              autoFocus
            />
          </>
        )}

        {step === 3 && (
          <p style={{ margin: 0 }}>
            配置完成。现在只需按住 <strong>CapsLock</strong> 或 <strong>鼠标侧键 X2</strong> 说话，松开即可直接上屏。
          </p>
        )}

        {error && <div className="alert-banner error" style={{ margin: 0 }}>{error}</div>}

        <div className="dialog-actions">
          {step < 3 && <button type="button" className="btn" onClick={onClose}>稍后配置</button>}
          {step === 1 && (
            <button type="button" className="btn btn-primary" disabled={busy} onClick={nextFromStep1}>
              下一步
            </button>
          )}
          {step === 2 && (
            <>
              <button type="button" className="btn" onClick={() => setStep(1)}>上一步</button>
              <button type="button" className="btn btn-primary" disabled={busy} onClick={saveStep2}>
                {busy ? '保存中…' : '保存并继续'}
              </button>
            </>
          )}
          {step === 3 && (
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => {
                onComplete();
                onClose();
              }}
            >
              开始使用
            </button>
          )}
        </div>
      </div>
    </dialog>
  );
}
