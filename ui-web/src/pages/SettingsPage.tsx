import React, { useEffect, useState } from 'react';
import {
  AudioLines,
  Cloud,
  Cpu,
  ExternalLink,
  FolderArchive,
  Globe,
  HardDrive,
  KeyRound,
  Keyboard,
  Languages,
  MessageSquare,
  Mic,
  Palette,
  Power,
  RotateCcw,
  Save,
  Sparkles,
  Subtitles,
  Wifi,
} from 'lucide-react';
import { callApi } from '../bridge';
import { SelectMenu, SettingsCard, SettingsExpander, ToggleSwitch } from '../components/Controls';
import type { SettingsData, ShortcutEntry, ThemeData } from '../types';

export function SettingsPage({
  settings,
  theme,
  onApplied,
  onOpenKeyModal,
  onOpenOnboarding,
  onToast,
}: {
  settings: SettingsData;
  theme: ThemeData;
  onApplied: (nextSettings: SettingsData, nextTheme: ThemeData) => void;
  onOpenKeyModal: (provider: string, region: string) => void;
  onOpenOnboarding: () => void;
  onToast: (msg: string) => void;
}) {
  const [draft, setDraft] = useState(settings.values);
  const [autostart, setAutostart] = useState(settings.autostart);
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testMsg, setTestMsg] = useState<{ ok: boolean; text: string } | null>(null);

  useEffect(() => {
    setDraft(settings.values);
    setAutostart(settings.autostart);
    setDirty(false);
  }, [settings]);

  const setField = <K extends keyof SettingsData['values']>(key: K, val: SettingsData['values'][K]) => {
    setDraft((prev) => ({ ...prev, [key]: val }));
    setDirty(true);
  };

  const presetKeys = new Set(settings.options.shortcut_presets.map((p) => p.key));
  const extraKeys = new Set(settings.options.extra_keys.map((e) => e.value).filter(Boolean));
  const enabledShortcuts = new Set(
    (draft.shortcuts || []).filter((s) => s.enabled !== false).map((s) => s.key)
  );
  const activeExtra =
    (draft.shortcuts || []).find((s) => s.enabled !== false && extraKeys.has(s.key))?.key || '';

  const rebuildShortcuts = (nextEnabled: Set<string>, nextExtra: string): ShortcutEntry[] => {
    const existing = new Map((draft.shortcuts || []).map((s) => [s.key, s]));
    const out: ShortcutEntry[] = [];
    for (const preset of settings.options.shortcut_presets) {
      if (nextEnabled.has(preset.key)) {
        out.push({
          suppress: true,
          hold_mode: true,
          ...existing.get(preset.key),
          key: preset.key,
          type: preset.type,
          enabled: true,
        });
      }
    }
    if (nextExtra) {
      out.push({
        suppress: true,
        hold_mode: true,
        ...existing.get(nextExtra),
        key: nextExtra,
        type: 'keyboard',
        enabled: true,
      });
    }
    for (const s of draft.shortcuts || []) {
      if (!presetKeys.has(s.key) && !extraKeys.has(s.key)) {
        out.push({ ...s });
      }
    }
    return out;
  };

  const toggleShortcutPreset = (key: string, checked: boolean) => {
    const next = new Set(enabledShortcuts);
    if (checked) next.add(key);
    else next.delete(key);
    setField('shortcuts', rebuildShortcuts(next, activeExtra));
  };

  const changeExtraShortcut = (nextExtra: string) => {
    setField('shortcuts', rebuildShortcuts(enabledShortcuts, nextExtra));
  };

  const handleSave = async () => {
    setSaving(true);
    try {
      const payload = {
        ...draft,
        quota_rpm: Number(draft.quota_rpm) || 10,
        quota_tpm: Number(draft.quota_tpm) || 10000,
        aliyun_free_seconds: Number(draft.aliyun_free_seconds) || 0,
        monthly_budget_usd: Number(draft.monthly_budget_usd) || 0,
        autostart,
      };
      const res = await callApi('save_settings', payload);
      if (!res.ok) {
        onToast(res.error || '保存设置失败');
        return;
      }
      if (res.settings && res.theme) {
        onApplied(res.settings, res.theme);
      }
      setDirty(false);
      onToast(res.warning || '设置已保存并立即生效');
    } finally {
      setSaving(false);
    }
  };

  const handleReset = () => {
    setDraft(settings.values);
    setAutostart(settings.autostart);
    setDirty(false);
  };

  const handleTest = async () => {
    setTesting(true);
    setTestMsg(null);
    try {
      const res = await callApi('test_connection');
      setTestMsg({ ok: res.ok, text: res.message });
    } finally {
      setTesting(false);
    }
  };

  const isAliyun = draft.stt_provider !== 'gemini';
  const keyInfo = isAliyun ? settings.keys.aliyun : settings.keys.gemini;

  return (
    <div className="page-container">
      <div className="page-header">
        <div>
          <h1 className="page-title">设置</h1>
          <p className="page-desc">
            修改保存在本机 user_settings.json，点击「保存并应用」即时热生效；API Key 单独加密隔离在 .env 中。
          </p>
        </div>
        <button type="button" className="btn btn-sm" onClick={onOpenOnboarding}>
          <Sparkles size={14} /> 新手引导…
        </button>
      </div>

      {/* 1. 识别服务与 API Key */}
      <h2 className="section-heading">识别服务与 API Key</h2>
      <div className="card-stack">
        <SettingsCard
          icon={<Cloud size={17} />}
          title="云端识别服务"
          description="阿里云百炼与 Google Gemini 的 Key 与用量分开记录，切换后立即生效。"
        >
          <SelectMenu
            value={draft.stt_provider}
            options={settings.options.providers}
            onChange={(v) => setField('stt_provider', v)}
            ariaLabel="云端识别服务"
            width={270}
          />
        </SettingsCard>

        {isAliyun && (
          <>
            <SettingsCard
              icon={<Cpu size={17} />}
              title="阿里云模型"
              description="fun-asr-realtime 延迟最低；qwen-audio-4-asr-streaming 国际站 $0.00005/秒、36000 秒免费额度；支持手填其他模型 ID。"
            >
              <div style={{ display: 'flex', flexDirection: 'column', gap: 6, alignItems: 'flex-end' }}>
                <SelectMenu
                  value={
                    settings.options.aliyun_models.includes(draft.aliyun_model)
                      ? draft.aliyun_model
                      : '__custom__'
                  }
                  options={[
                    ...settings.options.aliyun_models.map((m) => ({
                      value: m,
                      label:
                        m === 'qwen-audio-4-asr-streaming'
                          ? 'qwen-audio-4-asr-streaming（推荐 · 低价高准）'
                          : m === 'fun-asr-realtime'
                            ? 'fun-asr-realtime（默认 · 极速）'
                            : m,
                    })),
                    { value: '__custom__', label: '自定义模型 ID…' },
                  ]}
                  onChange={(v) => {
                    if (v !== '__custom__') setField('aliyun_model', v);
                  }}
                  ariaLabel="预设阿里云模型"
                  width={290}
                />
                <input
                  type="text"
                  className="field-input"
                  style={{ width: 290 }}
                  value={draft.aliyun_model}
                  onChange={(e) => setField('aliyun_model', e.target.value)}
                  placeholder="输入模型 ID"
                />
              </div>
            </SettingsCard>

            <SettingsCard
              icon={<Globe size={17} />}
              title="接入地域"
              description="新加坡国际站（dashscope-intl）与北京国内站（dashscope）的 API Key 不通用。"
            >
              <SelectMenu
                value={draft.aliyun_region}
                options={settings.options.regions}
                onChange={(v) => setField('aliyun_region', v)}
                ariaLabel="接入地域"
                width={270}
              />
            </SettingsCard>
          </>
        )}

        <SettingsCard
          icon={<KeyRound size={17} />}
          title={`${isAliyun ? '阿里云百炼' : 'Google Gemini'} API Key`}
          description={
            keyInfo.configured
              ? `已配置（${keyInfo.env_name} = ${keyInfo.masked}）`
              : `尚未配置 ${keyInfo.env_name}，点击右侧按钮填入或前往官网创建。`
          }
        >
          <button
            type="button"
            className="btn btn-primary btn-sm"
            onClick={() => onOpenKeyModal(draft.stt_provider, draft.aliyun_region)}
          >
            设置 / 更换 Key…
          </button>
          <button type="button" className="btn btn-sm" disabled={testing} onClick={handleTest}>
            <Wifi size={14} /> {testing ? '测试中…' : '测试连接'}
          </button>
          <button
            type="button"
            className="btn btn-subtle btn-sm"
            onClick={() => callApi('open_key_url', draft.stt_provider, draft.aliyun_region)}
          >
            <ExternalLink size={14} /> 官网
          </button>
        </SettingsCard>

        {testMsg && (
          <div className={`alert-banner${testMsg.ok ? '' : ' error'}`} style={{ margin: 0 }}>
            {testMsg.ok ? `✓ ${testMsg.text}` : `✗ ${testMsg.text}`}
          </div>
        )}
      </div>

      {/* 2. 识别与音频 */}
      <h2 className="section-heading">识别与音频</h2>
      <div className="card-stack">
        <SettingsCard icon={<AudioLines size={17} />} title="识别通道" description="Live 流式边说边传延迟最低，失败时自动回退整段识别。">
          <SelectMenu
            value={draft.stt_backend}
            options={settings.options.backends}
            onChange={(v) => setField('stt_backend', v)}
            width={270}
          />
        </SettingsCard>

        {!isAliyun && (
          <SettingsCard icon={<Sparkles size={17} />} title="Gemini 输出风格" description="智能整理会去语气词并整理数字；文件转录出字幕时自动使用逐字转写。">
            <SelectMenu
              value={draft.transcribe_mode}
              options={settings.options.modes}
              onChange={(v) => setField('transcribe_mode', v)}
              width={250}
            />
          </SettingsCard>
        )}

        <SettingsCard icon={<Languages size={17} />} title="识别语言" description="默认自动检测，中英混说无需切换。">
          <SelectMenu
            value={draft.language}
            options={settings.options.languages}
            onChange={(v) => setField('language', v)}
            width={230}
          />
        </SettingsCard>

        <SettingsCard icon={<Subtitles size={17} />} title="录音悬浮提示条" description="说话时屏幕下方显示「正在听…」状态或 Live 实时字幕，不抢焦点、鼠标穿透。">
          <SelectMenu
            value={draft.caption_mode}
            options={settings.options.captions}
            onChange={(v) => setField('caption_mode', v)}
            width={270}
          />
        </SettingsCard>

        <SettingsCard icon={<Sparkles size={17} />} title="启用热词词表（hot.txt）" description="既同步到云端热词表提示模型，也在本地做音素模糊纠错兜底。">
          <button type="button" className="btn btn-sm" onClick={() => callApi('open_hotwords')}>
            编辑 hot.txt
          </button>
          <ToggleSwitch checked={Boolean(draft.hot)} onChange={(v) => setField('hot', v)} label="启用热词词表" />
        </SettingsCard>

        <SettingsCard icon={<Mic size={17} />} title="按需开启麦克风（蓝牙耳机友好）" description="空闲时不常驻占用麦克风，避免蓝牙耳机被强制锁在低音质 HFP 通话模式。">
          <ToggleSwitch
            checked={Boolean(draft.mic_on_demand)}
            onChange={(v) => setField('mic_on_demand', v)}
            label="按需开启麦克风"
          />
        </SettingsCard>
      </div>

      {/* 3. 快捷键 */}
      <h2 className="section-heading">快捷键（按住说话，松开上屏）</h2>
      <SettingsExpander
        icon={<Keyboard size={17} />}
        title="听写触发键"
        description="至少保留一个启用快捷键，保存后立即重建监听；组合键可在 config_client.py 里自定义。"
        defaultOpen
      >
        {settings.options.shortcut_presets.map((preset) => (
          <div key={preset.key} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <span>{preset.label}</span>
            <ToggleSwitch
              checked={enabledShortcuts.has(preset.key)}
              onChange={(v) => toggleShortcutPreset(preset.key, v)}
              label={preset.label}
            />
          </div>
        ))}
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', paddingTop: 6, borderTop: '1px solid var(--border)' }}>
          <span>另加一个键盘键</span>
          <SelectMenu
            value={activeExtra}
            options={settings.options.extra_keys}
            onChange={changeExtraShortcut}
            width={180}
          />
        </div>
      </SettingsExpander>

      {/* 4. 输出与保存 */}
      <h2 className="section-heading">输出与保存</h2>
      <div className="card-stack">
        <SettingsCard
          icon={<MessageSquare size={17} />}
          title="剪贴板安全粘贴上屏"
          description="推荐默认开启：整段瞬出不卡顿，自动保护并还原图片/文件等非文本剪贴板；关闭则改用 Win32 SendInput 批量打字。"
        >
          <ToggleSwitch checked={Boolean(draft.paste)} onChange={(v) => setField('paste', v)} label="剪贴板安全粘贴上屏" />
        </SettingsCard>

        <SettingsCard icon={<HardDrive size={17} />} title="长期保存录音" description="便于在历史页回放或识别失败时一键重跑；历史文字始终保存。">
          <ToggleSwitch checked={Boolean(draft.save_audio)} onChange={(v) => setField('save_audio', v)} label="长期保存录音" />
        </SettingsCard>

        <SettingsCard icon={<FolderArchive size={17} />} title="新录音归档格式" description="推荐 24 kbps 单声道 Opus，体积最小且清晰；不改动已有录音。">
          <SelectMenu
            value={draft.audio_archive_format}
            options={settings.options.archive_formats}
            onChange={(v) => setField('audio_archive_format', v)}
            width={260}
          />
        </SettingsCard>

        <SettingsCard icon={<Sparkles size={17} />} title="启用 LLM 角色润色" description="识别结果以 LLM/ 角色名开头时交由对应模型翻译、润色或问答。">
          <ToggleSwitch checked={Boolean(draft.llm_enabled)} onChange={(v) => setField('llm_enabled', v)} label="启用 LLM 角色润色" />
        </SettingsCard>

        <SettingsCard icon={<Languages size={17} />} title="转换为繁体中文输出" description="通过 zhconv 将简体识别结果转为繁体。">
          <ToggleSwitch
            checked={Boolean(draft.traditional_convert)}
            onChange={(v) => setField('traditional_convert', v)}
            label="转换为繁体中文输出"
          />
        </SettingsCard>
      </div>

      {/* 5. 额度与预算 */}
      <h2 className="section-heading">额度与预算</h2>
      <div className="card-stack">
        {isAliyun ? (
          <SettingsCard
            icon={<AudioLines size={17} />}
            title="阿里云免费额度（音频秒）"
            description="在百炼控制台查看后填入（qwen-audio-4-asr-streaming 通常为 36000 秒）；填 0 不显示进度条。"
          >
            <input
              type="number"
              min="0"
              className="field-input field-input-num"
              value={String(draft.aliyun_free_seconds ?? 0)}
              onChange={(e) => setField('aliyun_free_seconds', Number(e.target.value))}
            />
          </SettingsCard>
        ) : (
          <>
            <SettingsCard icon={<AudioLines size={17} />} title="每分钟请求数上限（RPM）" description="Gemini 整段端点限额，Tier 1 实测为 10。">
              <input
                type="number"
                min="1"
                className="field-input field-input-num"
                value={String(draft.quota_rpm ?? 10)}
                onChange={(e) => setField('quota_rpm', Number(e.target.value))}
              />
            </SettingsCard>
            <SettingsCard icon={<AudioLines size={17} />} title="每分钟输入 Token 上限（TPM）" description="Tier 1 实测为 10000。">
              <input
                type="number"
                min="1"
                className="field-input field-input-num"
                value={String(draft.quota_tpm ?? 10000)}
                onChange={(e) => setField('quota_tpm', Number(e.target.value))}
              />
            </SettingsCard>
          </>
        )}

        <SettingsCard icon={<HardDrive size={17} />} title="每月预算（美元）" description="填 0 表示不设预算；超过 70% 变黄、100% 变红。">
          <input
            type="number"
            min="0"
            step="0.5"
            className="field-input field-input-num"
            value={String(draft.monthly_budget_usd ?? 0)}
            onChange={(e) => setField('monthly_budget_usd', Number(e.target.value))}
          />
        </SettingsCard>
      </div>

      {/* 6. 外观与系统 */}
      <h2 className="section-heading">外观与系统</h2>
      <div className="card-stack">
        <SettingsCard
          icon={<Palette size={17} />}
          title="界面风格与动态取色"
          description={`支持 WinUI 3（Fluent 2）与 Material 3 Expressive 双皮肤热切；自动读取 Windows 系统深浅色与强调色（当前 ${theme.tokens.accent}）。`}
        >
          <span className="accent-swatch" style={{ background: theme.tokens.accent }} title={`当前强调色 ${theme.tokens.accent}`} />
          <SelectMenu
            value={draft.gui_theme}
            options={settings.options.themes.filter((t) =>
              ['auto', 'winui3-light', 'winui3-dark', 'm3-auto', 'm3-light', 'm3-dark'].includes(t.value)
            )}
            onChange={(v) => setField('gui_theme', v)}
            width={280}
          />
        </SettingsCard>

        <SettingsCard icon={<Power size={17} />} title="开机自动启动" description="开机后静默最小化到系统托盘，不弹主窗口。">
          <ToggleSwitch
            checked={autostart}
            onChange={(v) => {
              setAutostart(v);
              setDirty(true);
            }}
            label="开机自动启动"
          />
        </SettingsCard>

        <SettingsCard icon={<Power size={17} />} title="启动时直接最小化到托盘" description="双击启动程序后直接在后台待命。">
          <ToggleSwitch
            checked={Boolean(draft.gui_start_minimized)}
            onChange={(v) => setField('gui_start_minimized', v)}
            label="启动时直接最小化到托盘"
          />
        </SettingsCard>

        <SettingsCard icon={<Power size={17} />} title="关闭窗口时最小化到托盘" description="点右上角 × 后继续后台听写；关闭此项则直接退出程序。">
          <ToggleSwitch
            checked={Boolean(draft.gui_close_to_tray)}
            onChange={(v) => setField('gui_close_to_tray', v)}
            label="关闭窗口时最小化到托盘"
          />
        </SettingsCard>
      </div>

      <div className="sticky-save-bar">
        <span style={{ fontSize: 13, color: dirty ? 'var(--accent)' : 'var(--muted)' }}>
          {dirty ? '有未保存的更改，点击右侧按钮立即生效' : '所有设置均为最新状态'}
        </span>
        <div className="toolbar-group">
          <button type="button" className="btn btn-sm" disabled={!dirty || saving} onClick={handleReset}>
            <RotateCcw size={14} /> 还原
          </button>
          <button type="button" className="btn btn-primary btn-sm" disabled={saving} onClick={handleSave}>
            <Save size={14} /> {saving ? '保存中…' : '保存并应用'}
          </button>
        </div>
      </div>
    </div>
  );
}
