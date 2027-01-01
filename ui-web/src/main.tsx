import React from 'react';
import ReactDOM from 'react-dom/client';
import App from './App';
import './styles/global.css';

// 原生桌面 App 手感：禁用浏览器默认右键菜单（保留输入框与划词复制）以及 Ctrl 缩放快捷键
window.addEventListener('contextmenu', (e) => {
  const target = e.target as HTMLElement | null;
  const isEditable = target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable);
  const hasSelection = Boolean(window.getSelection()?.toString());
  if (!isEditable && !hasSelection) {
    e.preventDefault();
  }
});

window.addEventListener('keydown', (e) => {
  if ((e.ctrlKey || e.metaKey) && ['+', '-', '=', '0'].includes(e.key)) {
    e.preventDefault();
  }
});

window.addEventListener(
  'wheel',
  (e) => {
    if (e.ctrlKey) e.preventDefault();
  },
  { passive: false }
);

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
