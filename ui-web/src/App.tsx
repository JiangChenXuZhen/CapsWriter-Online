import React, { useCallback, useEffect, useState } from 'react';
import {
  Activity,
  BarChart3,
  FileAudio,
  History,
  Home,
  Menu,
  Settings as SettingsIcon,
  Terminal,
} from 'lucide-react';
import { applyThemeToDom, callApi, subscribeEvent } from './bridge';
import { ApiKeyModal, OnboardingModal } from './components/Modals';
import { FilesPage } from './pages/FilesPage';
import { HistoryPage } from './pages/HistoryPage';
import { LogsPage } from './pages/LogsPage';
import { OverviewPage } from './pages/OverviewPage';
import { SettingsPage } from './pages/SettingsPage';
import { UsagePage } from './pages/UsagePage';
import type {
  BootstrapData,
  FileJob,
  LogEntry,
  OverviewData,
  PageId,
  SettingsData,
  ThemeData,
  UsageData,
} from './types';

const NAV_ITEMS: Array<{ id: PageId; label: string; icon: React.ReactNode }> = [
  { id: 'overview', label: '概览', icon: <Home size={18} /> },
  { id: 'history', label: '历史', icon: <History size={18} /> },
  { id: 'usage', label: '额度', icon: <BarChart3 size={18} /> },
  { id: 'files', label: '文件转录', icon: <FileAudio size={18} /> },
  { id: 'settings', label: '设置', icon: <SettingsIcon size={18} /> },
  { id: 'logs', label: '日志', icon: <Terminal size={18} /> },
];

interface ToastMsg {
  id: number;
  text: string;
}

export default function App() {
  const [boot, setBoot] = useState<BootstrapData | null>(null);
  const [page, setPage] = useState<PageId>('overview');
  const [navCollapsed, setNavCollapsed] = useState(false);

  const [theme, setTheme] = useState<ThemeData | null>(null);
  const [overview, setOverview] = useState<OverviewData | null>(null);
  const [usage, setUsage] = useState<UsageData | null>(null);
  const [settings, setSettings] = useState<SettingsData | null>(null);
  const [files, setFiles] = useState<FileJob[]>([]);
  const [logs, setLogs] = useState<LogEntry[]>([]);
  const [interim, setInterim] = useState('');
  const [historyTick, setHistoryTick] = useState(0);

  const [keyModal, setKeyModal] = useState<{ open: boolean; provider: string; region: string }>({
    open: false,
    provider: 'aliyun',
    region: 'sg',
  });
  const [onboardingOpen, setOnboardingOpen] = useState(false);
  const [toasts, setToasts] = useState<ToastMsg[]>([]);

  const pushToast = useCallback((text: string) => {
    const id = Date.now() + Math.random();
    setToasts((prev) => [...prev.slice(-2), { id, text }]);
    window.setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id));
    }, 3200);
  }, []);

  const refreshSettingsAndOverview = useCallback(async () => {
    const [nextSettings, nextOverview, nextUsage] = await Promise.all([
      callApi('get_settings'),
      callApi('get_overview'),
      callApi('get_usage'),
    ]);
    if (nextSettings) setSettings(nextSettings);
    if (nextOverview) setOverview(nextOverview);
    if (nextUsage) setUsage(nextUsage);
  }, []);

  // 首屏一次性 Bootstrap
  useEffect(() => {
    let alive = true;
    callApi('get_bootstrap').then((data) => {
      if (!alive || !data) return;
      setBoot(data);
      setTheme(data.theme);
      applyThemeToDom(data.theme);
      setOverview(data.overview);
      setUsage(data.usage);
      setSettings(data.settings);
      setFiles(data.files || []);
      setLogs(data.logs?.items || []);
      if (data.needs_onboarding) {
        setOnboardingOpen(true);
      }
    });
    return () => {
      alive = false;
    };
  }, []);

  // 订阅 Python 侧推送事件
  useEffect(() => {
    const unsubs = [
      subscribeEvent('overview', (payload) => {
        if (payload && typeof payload === 'object') setOverview(payload as OverviewData);
      }),
      subscribeEvent('usage', (payload) => {
        if (payload && typeof payload === 'object') setUsage(payload as UsageData);
      }),
      subscribeEvent('theme', (payload) => {
        if (payload && typeof payload === 'object') {
          const t = payload as ThemeData;
          setTheme(t);
          applyThemeToDom(t);
        }
      }),
      subscribeEvent('result', () => {
        setInterim('');
        setHistoryTick((n) => n + 1);
      }),
      subscribeEvent('recording', (payload) => {
        const active = Boolean((payload as { active?: boolean })?.active);
        if (!active) setInterim('');
        setOverview((prev) => (prev ? { ...prev, recording: active } : prev));
      }),
      subscribeEvent('interim', (payload) => {
        setInterim(String((payload as { text?: string })?.text || ''));
      }),
      subscribeEvent('notice', (payload) => {
        const msg = String((payload as { message?: string })?.message || '');
        if (msg) pushToast(msg);
      }),
      subscribeEvent('file', (payload) => {
        const job = payload as FileJob;
        if (!job?.path) return;
        setFiles((prev) => {
          const idx = prev.findIndex((f) => f.path === job.path);
          if (idx >= 0) {
            const copy = prev.slice();
            copy[idx] = job;
            return copy;
          }
          return [...prev, job];
        });
      }),
      subscribeEvent('log', (payload) => {
        const line = payload as LogEntry;
        if (!line?.text) return;
        setLogs((prev) => {
          const next = prev.length >= 2000 ? prev.slice(-1900) : prev.slice();
          next.push(line);
          return next;
        });
      }),
      subscribeEvent('navigate', (payload) => {
        const target = (payload as { page?: PageId })?.page;
        if (target && NAV_ITEMS.some((n) => n.id === target)) {
          setPage(target);
        }
      }),
    ];
    return () => unsubs.forEach((u) => u());
  }, [pushToast]);

  // 切到额度或历史页时静默刷新最新数据
  const switchPage = (next: PageId) => {
    setPage(next);
    if (next === 'usage') {
      callApi('get_usage').then((u) => u && setUsage(u));
    } else if (next === 'history') {
      setHistoryTick((n) => n + 1);
    } else if (next === 'overview') {
      callApi('get_overview').then((o) => o && setOverview(o));
    }
  };

  if (!boot || !theme || !overview || !usage || !settings) {
    return (
      <div style={{ display: 'grid', placeItems: 'center', height: '100%', color: 'var(--muted)' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <Activity size={18} />
          <span>正在加载 CapsWriter Online…</span>
        </div>
      </div>
    );
  }

  return (
    <div className={`app-shell${navCollapsed ? ' nav-collapsed' : ''}`}>
      <aside className="nav-pane" aria-label="主导航">
        <div className="nav-header">
          <button
            type="button"
            className="nav-collapse-btn"
            aria-label={navCollapsed ? '展开导航栏' : '折叠导航栏'}
            title={navCollapsed ? '展开导航栏' : '折叠导航栏'}
            onClick={() => setNavCollapsed((v) => !v)}
          >
            <Menu size={18} />
          </button>
          {!navCollapsed && (
            <div className="nav-brand">
              <span className="nav-brand-name">CapsWriter Online</span>
              <span className="nav-brand-sub">v{boot.version}</span>
            </div>
          )}
        </div>

        <nav className="nav-list">
          {NAV_ITEMS.map((item) => (
            <button
              key={item.id}
              type="button"
              className={`nav-item${page === item.id ? ' active' : ''}`}
              title={navCollapsed ? item.label : undefined}
              aria-current={page === item.id ? 'page' : undefined}
              onClick={() => switchPage(item.id)}
            >
              <span className="nav-item-icon">{item.icon}</span>
              {!navCollapsed && <span>{item.label}</span>}
            </button>
          ))}
        </nav>

        <div className="nav-footer" title={overview.status.title}>
          <span className={`status-dot ${overview.status.level}`} />
          {!navCollapsed && (
            <span style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>
              {overview.status.title}
            </span>
          )}
        </div>
      </aside>

      <main className="main-stage">
        <div className="page-scroll scroll-region">
          {page === 'overview' && (
            <OverviewPage
              key="overview"
              overview={overview}
              interim={interim}
              onNavigate={switchPage}
              onToast={pushToast}
            />
          )}
          {page === 'history' && (
            <HistoryPage key="history" refreshTick={historyTick} onToast={pushToast} />
          )}
          {page === 'usage' && (
            <UsagePage key="usage" usage={usage} onUsageUpdated={setUsage} onToast={pushToast} />
          )}
          {page === 'files' && (
            <FilesPage key="files" jobs={files} onJobsChange={setFiles} onToast={pushToast} />
          )}
          {page === 'settings' && (
            <SettingsPage
              key="settings"
              settings={settings}
              theme={theme}
              onApplied={(nextSettings, nextTheme) => {
                setSettings(nextSettings);
                setTheme(nextTheme);
                applyThemeToDom(nextTheme);
                callApi('get_overview').then((o) => o && setOverview(o));
                callApi('get_usage').then((u) => u && setUsage(u));
              }}
              onOpenKeyModal={(provider, region) =>
                setKeyModal({ open: true, provider, region })
              }
              onOpenOnboarding={() => setOnboardingOpen(true)}
              onToast={pushToast}
            />
          )}
          {page === 'logs' && (
            <LogsPage
              key="logs"
              logs={logs}
              onClearLogs={() => setLogs([])}
              onToast={pushToast}
            />
          )}
        </div>
      </main>

      <ApiKeyModal
        open={keyModal.open}
        provider={keyModal.provider}
        region={keyModal.region}
        onClose={() => setKeyModal((prev) => ({ ...prev, open: false }))}
        onSaved={(msg) => {
          pushToast(msg);
          refreshSettingsAndOverview();
        }}
      />

      <OnboardingModal
        open={onboardingOpen}
        settings={settings}
        onClose={() => setOnboardingOpen(false)}
        onComplete={() => {
          pushToast('配置完成，按住热键即可开始说话');
          refreshSettingsAndOverview();
        }}
      />

      {toasts.length > 0 && (
        <div className="toast-host" aria-live="polite">
          {toasts.map((t) => (
            <div key={t.id} className="toast-item">
              {t.text}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
