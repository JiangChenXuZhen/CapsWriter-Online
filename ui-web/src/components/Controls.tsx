import React, { useEffect, useId, useRef, useState } from 'react';
import { Check, ChevronDown } from 'lucide-react';
import type { OptionItem } from '../types';

export function SettingsCard({
  icon,
  title,
  description,
  children,
}: {
  icon?: React.ReactNode;
  title: string;
  description?: string;
  children?: React.ReactNode;
}) {
  return (
    <div className="settings-card">
      <div className="settings-card-main">
        {icon && <div className="settings-card-icon">{icon}</div>}
        <div className="settings-card-text">
          <div className="settings-card-title">{title}</div>
          {description && <div className="settings-card-desc">{description}</div>}
        </div>
      </div>
      {children && <div className="settings-card-control">{children}</div>}
    </div>
  );
}

export function SettingsExpander({
  icon,
  title,
  description,
  defaultOpen = false,
  headerRight,
  children,
}: {
  icon?: React.ReactNode;
  title: string;
  description?: string;
  defaultOpen?: boolean;
  headerRight?: React.ReactNode;
  children: React.ReactNode;
}) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <div className={`settings-expander${open ? ' open' : ''}`}>
      <button
        type="button"
        className="settings-expander-head"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        <div className="settings-card-main">
          {icon && <div className="settings-card-icon">{icon}</div>}
          <div className="settings-card-text">
            <div className="settings-card-title">{title}</div>
            {description && <div className="settings-card-desc">{description}</div>}
          </div>
        </div>
        <div className="settings-card-control">
          {headerRight}
          <ChevronDown size={16} className="settings-expander-chevron" />
        </div>
      </button>
      {open && <div className="settings-expander-body">{children}</div>}
    </div>
  );
}

export function ToggleSwitch({
  checked,
  onChange,
  disabled = false,
  label,
}: {
  checked: boolean;
  onChange: (next: boolean) => void;
  disabled?: boolean;
  label?: string;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      className="toggle-btn"
      onClick={() => onChange(!checked)}
    >
      <span className="toggle-state-text">{checked ? '开' : '关'}</span>
      <span className="toggle-track">
        <span className="toggle-thumb" />
      </span>
    </button>
  );
}

/**
 * 自定义视口自适应 Fluent/M3 下拉框（基于 HTML Popover API + CSS Anchor Positioning）：
 * 1. 悬停在收起的按钮上滚轮只滚动外层页面，绝不会误改当前选中的值。
 * 2. 展开后自动在视口边缘翻转，不裁切，列表内独立滚轮且 overscroll-behavior: contain 不带动背景页。
 */
export function SelectMenu({
  value,
  options,
  onChange,
  ariaLabel,
  width,
}: {
  value: string;
  options: OptionItem[];
  onChange: (value: string) => void;
  ariaLabel?: string;
  width?: number;
}) {
  const popId = useId();
  const triggerRef = useRef<HTMLButtonElement>(null);
  const popRef = useRef<HTMLDivElement>(null);
  const selected = options.find((o) => o.value === value);

  // 非 Anchor Positioning 浏览器的定位回退（WebView2 159 原生支持 position-area）
  useEffect(() => {
    const pop = popRef.current;
    const trig = triggerRef.current;
    if (!pop || !trig) return;
    const onBeforeToggle = (e: Event) => {
      const te = e as Event & { newState?: string };
      if (te.newState !== 'open') return;
      const supportsArea = typeof CSS !== 'undefined' && CSS.supports?.('position-area: block-end');
      if (!supportsArea) {
        const rect = trig.getBoundingClientRect();
        pop.style.position = 'fixed';
        pop.style.left = `${Math.max(8, Math.min(rect.left, window.innerWidth - 260))}px`;
        pop.style.top = `${Math.min(rect.bottom + 4, window.innerHeight - 240)}px`;
        pop.style.margin = '0';
      }
      pop.style.minWidth = `${Math.max(200, trig.offsetWidth)}px`;
    };
    pop.addEventListener('beforetoggle', onBeforeToggle);
    return () => pop.removeEventListener('beforetoggle', onBeforeToggle);
  }, []);

  const choose = (val: string) => {
    onChange(val);
    try {
      (popRef.current as (HTMLDivElement & { hidePopover?: () => void }) | null)?.hidePopover?.();
    } catch {
      // ignore
    }
  };

  return (
    <div className="select-wrap">
      <button
        ref={triggerRef}
        type="button"
        className="select-trigger"
        style={width ? { minWidth: width } : undefined}
        aria-label={ariaLabel}
        {...({ popovertarget: popId } as Record<string, string>)}
      >
        <span className="select-trigger-label">{selected?.label ?? value}</span>
        <ChevronDown size={15} className="select-trigger-icon" />
      </button>
      <div
        ref={popRef}
        id={popId}
        className="select-popover scroll-region"
        {...({ popover: 'auto' } as Record<string, string>)}
      >
        {options.map((opt) => {
          const isSel = opt.value === value;
          return (
            <button
              key={opt.value}
              type="button"
              className={`select-option${isSel ? ' selected' : ''}`}
              onClick={() => choose(opt.value)}
            >
              <span>{opt.label}</span>
              {isSel && <Check size={14} />}
            </button>
          );
        })}
      </div>
    </div>
  );
}
