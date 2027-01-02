export type PageId = 'overview' | 'history' | 'usage' | 'files' | 'settings' | 'logs';

export interface ThemeTokens {
  bg: string;
  layer: string;
  layer_border: string;
  surface: string;
  surface_alt: string;
  surface_hover: string;
  surface_pressed: string;
  flyout_bg: string;
  field: string;
  text: string;
  muted: string;
  border: string;
  border_strong: string;
  ctrl_bg: string;
  ctrl_hover: string;
  ctrl_pressed: string;
  ctrl_border: string;
  ctrl_border_edge: string;
  track: string;
  accent: string;
  accent_hover: string;
  accent_pressed: string;
  on_primary: string;
  accent2: string;
  tonal: string;
  on_tonal: string;
  select: string;
  on_select: string;
  ok: string;
  warn: string;
  bad: string;
}

export interface ThemeData {
  mode: string;
  resolved_mode: string;
  design: 'fluent' | 'm3';
  dark: boolean;
  system_dark: boolean;
  system_accent: string;
  tokens: ThemeTokens;
}

export interface RecentResult {
  id: string;
  ts: number;
  text: string;
  backend: string;
  fallback: boolean;
  duration: number;
  latency: number;
}

export interface OverviewData {
  status: {
    level: 'ok' | 'warn' | 'bad' | 'rec';
    title: string;
    detail: string;
  };
  started: boolean;
  key_ok: boolean;
  ready: boolean;
  auth_failed: boolean;
  recording: boolean;
  mic_ok: boolean;
  mic_level: number;
  pending: number;
  provider: 'aliyun' | 'gemini' | string;
  backend: string;
  model: string;
  hotkeys: string;
  conflicts: string[];
  last_error: string;
  today: { ok: number; failed: number; audio_seconds: number; cost_usd: number };
  month: { ok: number; audio_seconds: number; cost_usd: number; projection_usd: number };
  total_audio_seconds: number;
  aliyun_free_seconds: number;
  monthly_budget_usd: number;
  recent_results: RecentResult[];
}

export interface HistoryItem {
  id: string;
  task_id: string;
  ts: number;
  text: string;
  raw_text: string;
  output_text: string;
  audio: string;
  has_audio: boolean;
  status: string;
  backend: string;
  duration: number;
  retrying: boolean;
}

export interface HistoryPageData {
  ok: boolean;
  query: string;
  page: number;
  page_size: number;
  total: number;
  items: HistoryItem[];
}

export interface RetryResponse {
  ok: boolean;
  status: 'ok' | 'needs_confirm_silent' | 'empty' | 'error' | 'busy';
  record_id?: string;
  text?: string;
  raw_text?: string;
  duration?: number;
  backend?: string;
  message: string;
  record?: HistoryItem | null;
}

export interface UsageTotals {
  ok: number;
  failed: number;
  rate_limited: number;
  audio_seconds: number;
  input_tokens: number;
  cost_usd: number;
  projection_usd?: number;
}

export interface UsageData {
  provider: 'aliyun' | 'gemini' | string;
  model: string;
  region: string;
  price_per_second: number;
  price_per_minute_sync: number;
  price_per_minute_live: number;
  today: UsageTotals;
  month: UsageTotals;
  total: UsageTotals;
  window: {
    requests: number;
    input_tokens: number;
    rate_limited: number;
    live_sessions: number;
    cooldown: number;
    last_rate_limit_ts: number;
    limit_text: string;
  };
  limits: {
    quota_rpm: number;
    quota_tpm: number;
    aliyun_free_seconds: number;
    monthly_budget_usd: number;
  };
  daily_14: Array<{ iso: string; label: string; sync_min: number; live_min: number }>;
  console_url: string;
  key_url: string;
}

export interface FileJob {
  path: string;
  name: string;
  stage: string;
  stage_label: string;
  done: number;
  total: number;
  progress_text: string;
  result: string;
  outputs: string[];
  updated_at: number;
}

export interface KeyMaskInfo {
  provider: string;
  configured: boolean;
  masked: string;
  env_name: string;
}

export interface OptionItem {
  value: string;
  label: string;
}

export interface ShortcutEntry {
  key: string;
  type: 'keyboard' | 'mouse';
  suppress?: boolean;
  hold_mode?: boolean;
  enabled?: boolean;
  threshold?: number;
}

export interface SettingsData {
  values: Record<string, unknown> & {
    stt_provider: string;
    aliyun_model: string;
    aliyun_region: string;
    aliyun_workspace_id: string;
    stt_backend: string;
    transcribe_mode: string;
    language: string;
    caption_mode: string;
    hot: boolean;
    mic_on_demand: boolean;
    paste: boolean;
    save_audio: boolean;
    llm_enabled: boolean;
    traditional_convert: boolean;
    audio_archive_format: string;
    quota_rpm: number;
    quota_tpm: number;
    aliyun_free_seconds: number;
    monthly_budget_usd: number;
    gui_start_minimized: boolean;
    gui_close_to_tray: boolean;
    gui_theme: string;
    shortcuts: ShortcutEntry[];
  };
  autostart: boolean;
  keys: {
    aliyun: KeyMaskInfo;
    gemini: KeyMaskInfo;
  };
  options: {
    providers: OptionItem[];
    aliyun_models: string[];
    regions: OptionItem[];
    backends: OptionItem[];
    captions: OptionItem[];
    themes: OptionItem[];
    modes: OptionItem[];
    archive_formats: OptionItem[];
    languages: OptionItem[];
    shortcut_presets: Array<{ key: string; type: 'keyboard' | 'mouse'; label: string }>;
    extra_keys: OptionItem[];
  };
}

export interface LogEntry {
  levelno: number;
  level: string;
  text: string;
}

export interface LogsData {
  ok: boolean;
  level: string;
  items: LogEntry[];
}

export interface BootstrapData {
  version: string;
  ui_milestone: string;
  platform: string;
  theme: ThemeData;
  settings: SettingsData;
  overview: OverviewData;
  usage: UsageData;
  logs: LogsData;
  files: FileJob[];
  needs_onboarding: boolean;
}
