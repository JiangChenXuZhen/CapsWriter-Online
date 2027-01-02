import type {
  BootstrapData,
  FileJob,
  HistoryPageData,
  LogsData,
  OverviewData,
  RetryResponse,
  SettingsData,
  ThemeData,
  UsageData,
} from './types';

interface PyWebViewApi {
  get_bootstrap(): Promise<BootstrapData>;
  get_theme_tokens(mode?: string): Promise<ThemeData>;
  get_overview(): Promise<OverviewData>;
  copy_text(text: string): Promise<{ ok: boolean }>;
  reopen_audio(): Promise<{ ok: boolean }>;
  open_diary(): Promise<{ ok: boolean; error?: string }>;
  open_hotwords(): Promise<{ ok: boolean; error?: string }>;
  open_data_dir(): Promise<{ ok: boolean; error?: string }>;
  clear_llm_memory(): Promise<{ ok: boolean; error?: string }>;
  query_history(query: string, page: number, page_size: number): Promise<HistoryPageData>;
  open_audio_file(path: string): Promise<{ ok: boolean; error?: string }>;
  retry_history_record(record_id: string, force_silence?: boolean): Promise<RetryResponse>;
  get_usage(): Promise<UsageData>;
  clear_usage(): Promise<{ ok: boolean; usage?: UsageData; error?: string }>;
  open_console_url(provider?: string, region?: string): Promise<{ ok: boolean }>;
  open_key_url(provider?: string, region?: string): Promise<{ ok: boolean }>;
  pick_media_files(): Promise<{ ok: boolean; paths: string[]; error?: string }>;
  start_file_transcribe(paths: string[]): Promise<{ ok: boolean; jobs: FileJob[]; error?: string }>;
  clear_finished_files(): Promise<{ ok: boolean; jobs: FileJob[] }>;
  reveal_in_explorer(path: string): Promise<{ ok: boolean; error?: string }>;
  get_settings(): Promise<SettingsData>;
  save_settings(patch: Record<string, unknown>): Promise<{
    ok: boolean;
    error?: string;
    warning?: string;
    settings?: SettingsData;
    theme?: ThemeData;
  }>;
  set_api_key(provider: string, key: string): Promise<{
    ok: boolean;
    error?: string;
    key_status?: { provider: string; configured: boolean; masked: string; env_name: string };
  }>;
  test_connection(): Promise<{ ok: boolean; message: string }>;
  get_logs(level: string, limit: number): Promise<LogsData>;
  clear_logs(): Promise<{ ok: boolean }>;
  open_logs_dir(): Promise<{ ok: boolean; error?: string }>;
  win_minimize(): Promise<{ ok: boolean }>;
  win_toggle_maximize(): Promise<{ ok: boolean }>;
  win_close(): Promise<{ ok: boolean }>;
  quit_app(): Promise<{ ok: boolean }>;
}

declare global {
  interface Window {
    pywebview?: { api?: PyWebViewApi };
    __cwDispatch?: (eventName: string, payload: unknown) => void;
  }
}

type EventHandler = (payload: unknown) => void;
const listeners = new Map<string, Set<EventHandler>>();

window.__cwDispatch = (eventName: string, payload: unknown) => {
  const bucket = listeners.get(eventName);
  if (!bucket) return;
  bucket.forEach((fn) => {
    try {
      fn(payload);
    } catch {
      // ignore listener errors
    }
  });
};

export function subscribeEvent(eventName: string, fn: EventHandler): () => void {
  let bucket = listeners.get(eventName);
  if (!bucket) {
    bucket = new Set();
    listeners.set(eventName, bucket);
  }
  bucket.add(fn);
  return () => {
    bucket?.delete(fn);
  };
}

let readyPromise: Promise<PyWebViewApi | null> | null = null;

export function waitForApi(timeoutMs = 3000): Promise<PyWebViewApi | null> {
  if (window.pywebview?.api) {
    return Promise.resolve(window.pywebview.api);
  }
  if (readyPromise) return readyPromise;
  readyPromise = new Promise((resolve) => {
    let settled = false;
    const done = (api: PyWebViewApi | null) => {
      if (settled) return;
      settled = true;
      window.removeEventListener('pywebviewready', onReady);
      clearTimeout(timer);
      resolve(api);
    };
    const onReady = () => done(window.pywebview?.api ?? null);
    window.addEventListener('pywebviewready', onReady);
    const timer = window.setTimeout(() => done(window.pywebview?.api ?? null), timeoutMs);
  });
  return readyPromise;
}

export async function callApi<K extends keyof PyWebViewApi>(
  method: K,
  ...args: Parameters<PyWebViewApi[K]>
): Promise<Awaited<ReturnType<PyWebViewApi[K]>>> {
  const api = await waitForApi();
  if (!api) {
    return mockCall(method, args) as Awaited<ReturnType<PyWebViewApi[K]>>;
  }
  const fn = api[method] as (...a: unknown[]) => Promise<unknown>;
  return (await fn.apply(api, args)) as Awaited<ReturnType<PyWebViewApi[K]>>;
}

export function applyThemeToDom(themeData: ThemeData): void {
  const root = document.documentElement;
  root.dataset.design = themeData.design;
  root.dataset.mode = themeData.dark ? 'dark' : 'light';
  root.style.colorScheme = themeData.dark ? 'dark' : 'light';
  const t = themeData.tokens;
  const entries: Array<[string, string]> = [
    ['--bg', t.bg],
    ['--layer', t.layer],
    ['--layer-border', t.layer_border],
    ['--surface', t.surface],
    ['--surface-alt', t.surface_alt],
    ['--surface-hover', t.surface_hover],
    ['--surface-pressed', t.surface_pressed],
    ['--flyout-bg', t.flyout_bg],
    ['--field', t.field],
    ['--text', t.text],
    ['--muted', t.muted],
    ['--border', t.border],
    ['--border-strong', t.border_strong],
    ['--ctrl-bg', t.ctrl_bg],
    ['--ctrl-hover', t.ctrl_hover],
    ['--ctrl-pressed', t.ctrl_pressed],
    ['--ctrl-border', t.ctrl_border],
    ['--ctrl-border-edge', t.ctrl_border_edge],
    ['--track', t.track],
    ['--accent', t.accent],
    ['--accent-hover', t.accent_hover],
    ['--accent-pressed', t.accent_pressed],
    ['--on-primary', t.on_primary],
    ['--accent2', t.accent2],
    ['--tonal', t.tonal],
    ['--on-tonal', t.on_tonal],
    ['--select', t.select],
    ['--on-select', t.on_select],
    ['--ok', t.ok],
    ['--warn', t.warn],
    ['--bad', t.bad],
  ];
  for (const [key, val] of entries) {
    root.style.setProperty(key, val);
  }
}

export function fmtDuration(seconds: number): string {
  if (!seconds || seconds < 0) return '0 秒';
  if (seconds < 60) return `${seconds.toFixed(seconds < 10 ? 1 : 0)} 秒`;
  return `${(seconds / 60).toFixed(1)} 分钟`;
}

export function fmtMoney(usd: number): string {
  if (!Number.isFinite(usd)) return '$0.000';
  return usd < 1 ? `$${usd.toFixed(3)}` : `$${usd.toFixed(2)}`;
}

export function fmtTime(ts: number): string {
  if (!ts) return '—';
  const d = new Date(ts * 1000);
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function fmtClock(ts: number): string {
  if (!ts) return '';
  const d = new Date(ts * 1000);
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

// 浏览器预览降级数据（无 pywebview 宿主时确保可独立预览不崩溃）
const FALLBACK_THEME: ThemeData = {
  mode: 'auto',
  resolved_mode: 'winui3-light',
  design: 'fluent',
  dark: false,
  system_dark: false,
  system_accent: '#005fb8',
  tokens: {
    bg: '#f3f3f3',
    layer: 'rgba(255, 255, 255, 0.50)',
    layer_border: 'rgba(0, 0, 0, 0.058)',
    surface: 'rgba(255, 255, 255, 0.72)',
    surface_alt: 'rgba(249, 249, 249, 0.65)',
    surface_hover: 'rgba(0, 0, 0, 0.0373)',
    surface_pressed: 'rgba(0, 0, 0, 0.0241)',
    flyout_bg: '#fcfcfc',
    field: '#ffffff',
    text: '#1a1a1a',
    muted: '#5c5c5c',
    border: 'rgba(0, 0, 0, 0.058)',
    border_strong: 'rgba(0, 0, 0, 0.14)',
    ctrl_bg: 'rgba(255, 255, 255, 0.72)',
    ctrl_hover: 'rgba(249, 249, 249, 0.50)',
    ctrl_pressed: 'rgba(249, 249, 249, 0.30)',
    ctrl_border: 'rgba(0, 0, 0, 0.058)',
    ctrl_border_edge: 'rgba(0, 0, 0, 0.16)',
    track: '#e0e0e0',
    accent: '#005fb8',
    accent_hover: '#196ebf',
    accent_pressed: '#004f9a',
    on_primary: '#ffffff',
    accent2: '#008272',
    tonal: '#e5f1fb',
    on_tonal: '#1a1a1a',
    select: '#e5f1fb',
    on_select: '#1a1a1a',
    ok: '#0f7b0f',
    warn: '#9d5d00',
    bad: '#c42b1c',
  },
};

function mockCall(method: string, _args: unknown[]): unknown {
  if (method === 'get_bootstrap') {
    return {
      version: '1.1.0',
      ui_milestone: '1.1.0-m1',
      platform: 'win32',
      theme: FALLBACK_THEME,
      needs_onboarding: false,
      overview: {
        status: { level: 'ok', title: '预览模式', detail: '当前未连接 pywebview 宿主' },
        started: true,
        key_ok: true,
        ready: true,
        auth_failed: false,
        recording: false,
        mic_ok: true,
        mic_level: 0.12,
        pending: 0,
        provider: 'aliyun',
        backend: 'live',
        model: 'qwen-audio-4-asr-streaming',
        hotkeys: 'CapsLock / 鼠标侧键 X2',
        conflicts: [],
        last_error: '',
        today: { ok: 12, failed: 0, audio_seconds: 145, cost_usd: 0.007 },
        month: { ok: 120, audio_seconds: 1800, cost_usd: 0.09, projection_usd: 0.27 },
        total_audio_seconds: 1800,
        aliyun_free_seconds: 36000,
        monthly_budget_usd: 5,
        recent_results: [],
      },
      usage: {
        provider: 'aliyun',
        model: 'qwen-audio-4-asr-streaming',
        region: 'sg',
        price_per_second: 0.00005,
        price_per_minute_sync: 0.003,
        price_per_minute_live: 0.003,
        today: { ok: 12, failed: 0, rate_limited: 0, audio_seconds: 145, input_tokens: 0, cost_usd: 0.007 },
        month: { ok: 120, failed: 1, rate_limited: 0, audio_seconds: 1800, input_tokens: 0, cost_usd: 0.09, projection_usd: 0.27 },
        total: { ok: 120, failed: 1, rate_limited: 0, audio_seconds: 1800, input_tokens: 0, cost_usd: 0.09 },
        window: { requests: 0, input_tokens: 0, rate_limited: 0, live_sessions: 0, cooldown: 0, last_rate_limit_ts: 0, limit_text: '' },
        limits: { quota_rpm: 10, quota_tpm: 10000, aliyun_free_seconds: 36000, monthly_budget_usd: 5 },
        daily_14: [],
        console_url: '',
        key_url: '',
      },
      settings: {
        values: {
          stt_provider: 'aliyun',
          aliyun_model: 'qwen-audio-4-asr-streaming',
          aliyun_region: 'sg',
          aliyun_workspace_id: '',
          stt_backend: 'live',
          transcribe_mode: 'smart',
          language: 'auto',
          caption_mode: 'status',
          hot: true,
          mic_on_demand: false,
          paste: true,
          save_audio: true,
          llm_enabled: true,
          traditional_convert: false,
          audio_archive_format: 'opus',
          quota_rpm: 10,
          quota_tpm: 10000,
          aliyun_free_seconds: 36000,
          monthly_budget_usd: 0,
          gui_start_minimized: false,
          gui_close_to_tray: true,
          gui_theme: 'auto',
          shortcuts: [{ key: 'caps_lock', type: 'keyboard', suppress: true, hold_mode: true, enabled: true }],
        },
        autostart: false,
        keys: {
          aliyun: { provider: 'aliyun', configured: true, masked: 'sk-a••••1234', env_name: 'ALIYUN-APIKEY' },
          gemini: { provider: 'gemini', configured: false, masked: '', env_name: 'GEMINI_API_KEY' },
        },
        options: {
          providers: [{ value: 'aliyun', label: '阿里云百炼（推荐）' }, { value: 'gemini', label: 'Google Gemini' }],
          aliyun_models: ['fun-asr-realtime', 'qwen-audio-4-asr-streaming', 'qwen-audio-3.1-asr-flash-streaming'],
          regions: [{ value: 'sg', label: '新加坡（国际站）' }, { value: 'cn', label: '北京（国内站）' }],
          backends: [{ value: 'live', label: 'Live 流式' }, { value: 'sync', label: '整段识别' }],
          captions: [{ value: 'off', label: '不显示' }, { value: 'status', label: '显示状态' }, { value: 'live', label: '实时字幕' }],
          themes: [
            { value: 'auto', label: 'WinUI 3 · 跟随系统深浅色（推荐）' },
            { value: 'winui3-light', label: 'WinUI 3 · 浅色' },
            { value: 'winui3-dark', label: 'WinUI 3 · 深色' },
            { value: 'm3-auto', label: 'Material 3 Expressive · 跟随系统' },
            { value: 'm3-light', label: 'Material 3 Expressive · 浅色' },
            { value: 'm3-dark', label: 'Material 3 Expressive · 深色' },
          ],
          modes: [{ value: 'smart', label: '智能整理' }, { value: 'verbatim', label: '逐字转写' }],
          archive_formats: [{ value: 'opus', label: 'Opus' }, { value: 'mp3', label: 'MP3' }, { value: 'wav', label: 'WAV' }],
          languages: [{ value: 'auto', label: '自动检测' }],
          shortcut_presets: [{ key: 'caps_lock', type: 'keyboard', label: 'CapsLock' }],
          extra_keys: [{ value: '', label: '（不另加）' }],
        },
      },
      logs: { ok: true, level: 'INFO', items: [] },
      files: [],
    };
  }
  if (method === 'query_history') {
    return { ok: true, query: '', page: 1, page_size: 50, total: 0, items: [] };
  }
  return { ok: true };
}
