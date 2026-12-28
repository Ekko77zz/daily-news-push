from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from jinja2 import Environment, select_autoescape

if TYPE_CHECKING:
    from src.curator import CuratedReport

_WEEKDAYS_ZH = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

_JINJA_ENV = Environment(
    autoescape=select_autoescape(["html", "xml"]),
    trim_blocks=True,
    lstrip_blocks=True,
)

_REPORT_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <meta name="color-scheme" content="light dark">
  <title>{{ site_title }} · {{ date_str }}</title>
  <style>
    :root {
      --bg: #f6f5f0;
      --bg-glass: rgba(246, 245, 240, 0.86);
      --surface: #ffffff;
      --surface-soft: #faf9f5;
      --surface-muted: #edece6;
      --text: #17191c;
      --text-body: #2c313a;
      --text-secondary: #5c6370;
      --text-muted: #868e9c;
      --border: #e5e2d9;
      --border-strong: #d5d1c5;
      --accent: #1d4ed8;
      --accent-soft: #eef4ff;
      --accent-strong: #1e3a8a;
      --accent-border: #c7d9fe;
      --world-accent: #0f766e;
      --world-soft: #ecfdf5;
      --highlight-bg: linear-gradient(145deg, #ffffff 0%, #f3f6ff 100%);
      --highlight-border: #d4e0fc;
      --badge-bg: #f1f3f7;
      --badge-text: #3b4252;
      --btn-bg: #f8f7f3;
      --btn-hover: #ebe9e1;
      --toast-bg: rgba(23, 25, 28, 0.92);
      --toast-text: #f8fafc;
      --shadow-sm: 0 1px 3px rgba(15, 23, 42, 0.04);
      --shadow: 0 6px 22px rgba(15, 23, 42, 0.055);
      --reader-font-size: 1.05rem;
    }

    @media (prefers-color-scheme: dark) {
      :root:not([data-theme="light"]) {
        --bg: #0c1017;
        --bg-glass: rgba(12, 16, 23, 0.86);
        --surface: #141a24;
        --surface-soft: #18202c;
        --surface-muted: #1e2736;
        --text: #eef2f6;
        --text-body: #d5dde7;
        --text-secondary: #94a0b2;
        --text-muted: #697588;
        --border: #232d3f;
        --border-strong: #303d54;
        --accent: #60a5fa;
        --accent-soft: rgba(59, 130, 246, 0.15);
        --accent-strong: #93c5fd;
        --accent-border: rgba(96, 165, 250, 0.32);
        --world-accent: #34d399;
        --world-soft: rgba(16, 185, 129, 0.14);
        --highlight-bg: linear-gradient(145deg, #151d2a 0%, #172033 100%);
        --highlight-border: #293a5a;
        --badge-bg: #1e2736;
        --badge-text: #c6d0df;
        --btn-bg: #1a2230;
        --btn-hover: #253043;
        --toast-bg: rgba(241, 245, 249, 0.95);
        --toast-text: #0f172a;
        --shadow-sm: 0 1px 3px rgba(0, 0, 0, 0.28);
        --shadow: 0 10px 28px rgba(0, 0, 0, 0.38);
      }
    }

    :root[data-theme="dark"] {
      --bg: #0c1017;
      --bg-glass: rgba(12, 16, 23, 0.86);
      --surface: #141a24;
      --surface-soft: #18202c;
      --surface-muted: #1e2736;
      --text: #eef2f6;
      --text-body: #d5dde7;
      --text-secondary: #94a0b2;
      --text-muted: #697588;
      --border: #232d3f;
      --border-strong: #303d54;
      --accent: #60a5fa;
      --accent-soft: rgba(59, 130, 246, 0.15);
      --accent-strong: #93c5fd;
      --accent-border: rgba(96, 165, 250, 0.32);
      --world-accent: #34d399;
      --world-soft: rgba(16, 185, 129, 0.14);
      --highlight-bg: linear-gradient(145deg, #151d2a 0%, #172033 100%);
      --highlight-border: #293a5a;
      --badge-bg: #1e2736;
      --badge-text: #c6d0df;
      --btn-bg: #1a2230;
      --btn-hover: #253043;
      --toast-bg: rgba(241, 245, 249, 0.95);
      --toast-text: #0f172a;
      --shadow-sm: 0 1px 3px rgba(0, 0, 0, 0.28);
      --shadow: 0 10px 28px rgba(0, 0, 0, 0.38);
    }

    :root[data-theme="light"] {
      --bg: #f6f5f0;
      --bg-glass: rgba(246, 245, 240, 0.86);
      --surface: #ffffff;
      --surface-soft: #faf9f5;
      --surface-muted: #edece6;
      --text: #17191c;
      --text-body: #2c313a;
      --text-secondary: #5c6370;
      --text-muted: #868e9c;
      --border: #e5e2d9;
      --border-strong: #d5d1c5;
      --accent: #1d4ed8;
      --accent-soft: #eef4ff;
      --accent-strong: #1e3a8a;
      --accent-border: #c7d9fe;
      --world-accent: #0f766e;
      --world-soft: #ecfdf5;
      --highlight-bg: linear-gradient(145deg, #ffffff 0%, #f3f6ff 100%);
      --highlight-border: #d4e0fc;
      --badge-bg: #f1f3f7;
      --badge-text: #3b4252;
      --btn-bg: #f8f7f3;
      --btn-hover: #ebe9e1;
      --toast-bg: rgba(23, 25, 28, 0.92);
      --toast-text: #f8fafc;
      --shadow-sm: 0 1px 3px rgba(15, 23, 42, 0.04);
      --shadow: 0 6px 22px rgba(15, 23, 42, 0.055);
    }

    :root[data-font="sm"] { --reader-font-size: 0.98rem; }
    :root[data-font="md"] { --reader-font-size: 1.06rem; }
    :root[data-font="lg"] { --reader-font-size: 1.16rem; }

    * {
      box-sizing: border-box;
      -webkit-tap-highlight-color: transparent;
    }

    html, body {
      margin: 0;
      padding: 0;
      background-color: var(--bg);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", "Microsoft YaHei", "Segoe UI", Roboto, sans-serif;
      line-height: 1.7;
      -webkit-font-smoothing: antialiased;
      text-rendering: optimizeLegibility;
    }

    .container {
      max-width: 740px;
      margin: 0 auto;
      padding: 18px 15px 56px;
    }

    /* Masthead */
    .page-header {
      display: flex;
      align-items: flex-start;
      justify-content: space-between;
      gap: 12px;
      padding: 8px 2px 18px;
      margin-bottom: 16px;
      border-bottom: 1px solid var(--border);
    }

    .eyebrow {
      font-size: 0.73rem;
      font-weight: 700;
      letter-spacing: 0.12em;
      text-transform: uppercase;
      color: var(--accent);
      margin-bottom: 4px;
    }

    .site-title {
      margin: 0;
      font-size: 1.6rem;
      font-weight: 800;
      letter-spacing: -0.02em;
      line-height: 1.25;
      color: var(--text);
    }

    .meta-row {
      margin-top: 8px;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 6px 10px;
      font-size: 0.83rem;
      color: var(--text-secondary);
    }

    .meta-dot {
      color: var(--text-muted);
    }

    .theme-toggle {
      flex-shrink: 0;
      display: inline-flex;
      align-items: center;
      gap: 5px;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text);
      border-radius: 999px;
      padding: 7px 13px;
      font-size: 0.82rem;
      font-weight: 600;
      cursor: pointer;
      box-shadow: var(--shadow-sm);
      transition: background-color 0.15s ease, border-color 0.15s ease;
    }

    .theme-toggle:hover {
      background: var(--surface-muted);
    }

    /* 30s Highlights Bento Card */
    .highlight-card {
      position: relative;
      background: var(--highlight-bg);
      border: 1px solid var(--highlight-border);
      border-radius: 18px;
      padding: 18px 18px 16px;
      margin-bottom: 18px;
      box-shadow: var(--shadow);
      overflow: hidden;
    }

    .highlight-card::before {
      content: "";
      position: absolute;
      left: 0;
      top: 0;
      right: 0;
      height: 3px;
      background: linear-gradient(90deg, var(--accent), #7c3aed);
    }

    .highlight-header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      margin-bottom: 12px;
    }

    .highlight-title {
      margin: 0;
      font-size: 1.02rem;
      font-weight: 700;
      color: var(--accent-strong);
      letter-spacing: 0.01em;
    }

    .highlight-tag {
      font-size: 0.72rem;
      font-weight: 600;
      color: var(--accent);
      background: var(--accent-soft);
      padding: 2px 9px;
      border-radius: 999px;
    }

    .highlight-list {
      list-style: none;
      margin: 0;
      padding: 0;
      display: flex;
      flex-direction: column;
      gap: 10px;
    }

    .highlight-list li {
      display: flex;
      align-items: flex-start;
      gap: 10px;
      font-size: 0.94rem;
      line-height: 1.65;
      color: var(--text-body);
    }

    .hl-num {
      flex-shrink: 0;
      margin-top: 3px;
      width: 20px;
      height: 20px;
      border-radius: 6px;
      background: var(--accent-soft);
      color: var(--accent-strong);
      font-size: 0.72rem;
      font-weight: 700;
      display: inline-flex;
      align-items: center;
      justify-content: center;
    }

    /* Sticky Frosted Tab Bar */
    .tab-bar {
      position: sticky;
      top: 0;
      z-index: 20;
      display: flex;
      gap: 6px;
      padding: 10px 4px;
      margin: 0 -4px 18px;
      background: var(--bg-glass);
      -webkit-backdrop-filter: blur(14px);
      backdrop-filter: blur(14px);
      border-bottom: 1px solid var(--border);
      overflow-x: auto;
      scrollbar-width: none;
      -webkit-overflow-scrolling: touch;
    }

    .tab-bar::-webkit-scrollbar {
      display: none;
    }

    .tab-btn {
      flex: 1 0 auto;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text-secondary);
      border-radius: 999px;
      padding: 8px 15px;
      font-size: 0.86rem;
      font-weight: 600;
      cursor: pointer;
      white-space: nowrap;
      transition: all 0.16s ease;
    }

    .tab-btn:hover {
      border-color: var(--border-strong);
      color: var(--text);
    }

    .tab-btn.active {
      background: var(--text);
      border-color: var(--text);
      color: var(--surface);
      box-shadow: var(--shadow-sm);
    }

    /* Sections & Editorial News Cards */
    .news-section {
      margin-bottom: 28px;
    }

    .section-heading {
      margin: 10px 2px 14px;
      font-size: 1.08rem;
      font-weight: 800;
      color: var(--text);
      display: flex;
      align-items: center;
      justify-content: space-between;
      letter-spacing: -0.01em;
    }

    .section-heading-left {
      display: inline-flex;
      align-items: center;
      gap: 8px;
    }

    .section-pill {
      width: 4px;
      height: 16px;
      border-radius: 99px;
      background: var(--accent);
    }

    .news-section[data-section="world_politics"] .section-pill {
      background: var(--world-accent);
    }

    .section-count {
      font-size: 0.78rem;
      font-weight: 600;
      color: var(--text-muted);
    }

    .news-card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 16px;
      padding: 17px 17px 15px;
      margin-bottom: 13px;
      box-shadow: var(--shadow-sm);
      transition: transform 0.15s ease, box-shadow 0.15s ease, border-color 0.15s ease;
    }

    .news-card.has-full:hover {
      border-color: var(--accent-border);
      box-shadow: var(--shadow);
    }

    .card-top {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      margin-bottom: 9px;
    }

    .source-list {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 6px;
    }

    .card-index {
      font-size: 0.75rem;
      font-weight: 800;
      color: var(--text-muted);
      font-variant-numeric: tabular-nums;
      margin-right: 2px;
    }

    .source-badge {
      display: inline-flex;
      align-items: center;
      background: var(--badge-bg);
      color: var(--badge-text);
      border-radius: 6px;
      padding: 2px 8px;
      font-size: 0.75rem;
      font-weight: 600;
      line-height: 1.5;
    }

    .full-badge {
      flex-shrink: 0;
      font-size: 0.72rem;
      font-weight: 600;
      color: var(--accent-strong);
      background: var(--accent-soft);
      border-radius: 999px;
      padding: 2px 8px;
    }

    .news-card h3 {
      margin: 0 0 9px;
      font-size: 1.08rem;
      font-weight: 750;
      line-height: 1.48;
      letter-spacing: -0.005em;
      color: var(--text);
    }

    .card-title-link {
      color: inherit;
      text-decoration: none;
      display: block;
    }

    .card-title-link:hover {
      color: var(--accent);
    }

    .news-summary {
      margin: 0;
      font-size: 0.945rem;
      line-height: 1.76;
      color: var(--text-secondary);
      text-align: justify;
    }

    .card-actions {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      margin-top: 14px;
      padding-top: 11px;
      border-top: 1px dashed var(--border);
    }

    .card-actions.compact {
      justify-content: flex-end;
    }

    .btn-read,
    .btn-copy {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 5px;
      border-radius: 10px;
      padding: 7px 13px;
      font-size: 0.83rem;
      font-weight: 650;
      text-decoration: none;
      cursor: pointer;
      transition: all 0.15s ease;
    }

    .btn-read {
      background: var(--accent-soft);
      color: var(--accent-strong);
      border: 1px solid var(--accent-border);
    }

    .btn-read:hover {
      background: var(--accent);
      border-color: var(--accent);
      color: #ffffff;
    }

    .btn-read-meta {
      font-weight: 500;
      opacity: 0.82;
      font-size: 0.77rem;
    }

    .btn-copy {
      background: var(--btn-bg);
      color: var(--text-secondary);
      border: 1px solid var(--border);
      font-weight: 500;
    }

    .btn-copy:hover {
      background: var(--btn-hover);
      color: var(--text);
    }

    /* Level-2 In-Page Full-Screen Reader View */
    .reader-view {
      min-height: 100vh;
      background: var(--bg);
    }

    .reader-progress-track {
      position: fixed;
      top: 0;
      left: 0;
      right: 0;
      height: 3px;
      background: transparent;
      z-index: 60;
    }

    .reader-progress-bar {
      height: 100%;
      width: 0%;
      background: linear-gradient(90deg, var(--accent), #7c3aed);
      transition: width 0.08s linear;
    }

    .reader-topbar {
      position: sticky;
      top: 0;
      z-index: 45;
      background: var(--bg-glass);
      -webkit-backdrop-filter: blur(14px);
      backdrop-filter: blur(14px);
      border-bottom: 1px solid var(--border);
    }

    .reader-topbar-inner {
      max-width: 720px;
      margin: 0 auto;
      padding: 10px 14px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
    }

    .btn-back {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text);
      border-radius: 999px;
      padding: 6px 13px;
      font-size: 0.84rem;
      font-weight: 650;
      cursor: pointer;
      box-shadow: var(--shadow-sm);
    }

    .btn-back:hover {
      background: var(--surface-muted);
    }

    .reader-controls {
      display: inline-flex;
      align-items: center;
      gap: 6px;
    }

    .font-btn {
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text-secondary);
      border-radius: 8px;
      padding: 5px 9px;
      font-size: 0.78rem;
      font-weight: 700;
      cursor: pointer;
    }

    .font-btn.active {
      background: var(--accent-soft);
      color: var(--accent-strong);
      border-color: var(--accent-border);
    }

    .reader-container {
      max-width: 700px;
      margin: 0 auto;
      padding: 20px 16px 64px;
    }

    .reader-article {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 20px;
      padding: 24px 20px 26px;
      box-shadow: var(--shadow);
    }

    .reader-cat-row {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px;
      margin-bottom: 12px;
    }

    .reader-cat-pill {
      font-size: 0.76rem;
      font-weight: 700;
      padding: 3px 10px;
      border-radius: 999px;
      background: var(--accent-soft);
      color: var(--accent-strong);
    }

    .reader-cat-pill.world {
      background: var(--world-soft);
      color: var(--world-accent);
    }

    .reader-trans-pill {
      font-size: 0.74rem;
      font-weight: 600;
      padding: 3px 9px;
      border-radius: 999px;
      background: var(--surface-muted);
      color: var(--text-secondary);
    }

    .reader-title {
      margin: 0 0 14px;
      font-size: 1.42rem;
      font-weight: 800;
      line-height: 1.42;
      letter-spacing: -0.015em;
      color: var(--text);
    }

    .reader-meta {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 6px 10px;
      padding-bottom: 16px;
      margin-bottom: 18px;
      border-bottom: 1px solid var(--border);
      font-size: 0.82rem;
      color: var(--text-muted);
    }

    .reader-lead {
      background: var(--surface-soft);
      border-left: 3.5px solid var(--accent);
      border-radius: 0 12px 12px 0;
      padding: 13px 15px;
      margin-bottom: 22px;
    }

    .reader-lead-label {
      font-size: 0.74rem;
      font-weight: 700;
      color: var(--accent-strong);
      letter-spacing: 0.06em;
      margin-bottom: 4px;
    }

    .reader-lead p {
      margin: 0;
      font-size: 0.94rem;
      line-height: 1.72;
      color: var(--text-secondary);
    }

    .reader-body p {
      margin: 0 0 1.15em;
      font-size: var(--reader-font-size);
      line-height: 1.9;
      color: var(--text-body);
      letter-spacing: 0.01em;
      text-align: justify;
    }

    .reader-body p:last-child {
      margin-bottom: 0;
    }

    .orig-drawer {
      margin-top: 24px;
      border: 1px solid var(--border);
      border-radius: 12px;
      background: var(--surface-soft);
      overflow: hidden;
    }

    .orig-drawer summary {
      padding: 11px 15px;
      font-size: 0.85rem;
      font-weight: 650;
      color: var(--text-secondary);
      cursor: pointer;
      user-select: none;
    }

    .orig-drawer-body {
      padding: 4px 15px 15px;
      border-top: 1px solid var(--border);
    }

    .orig-drawer-body p {
      margin: 10px 0 0;
      font-size: 0.9rem;
      line-height: 1.72;
      color: var(--text-secondary);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Georgia, sans-serif;
    }

    .reader-footer-actions {
      margin-top: 24px;
      padding-top: 16px;
      border-top: 1px solid var(--border);
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
    }

    .reader-nav-grid {
      margin-top: 16px;
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 10px;
    }

    .reader-nav-btn {
      display: flex;
      flex-direction: column;
      gap: 4px;
      text-align: left;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 12px 14px;
      cursor: pointer;
      color: var(--text);
      box-shadow: var(--shadow-sm);
      transition: border-color 0.15s ease;
    }

    .reader-nav-btn.next {
      text-align: right;
    }

    .reader-nav-btn:hover {
      border-color: var(--accent-border);
    }

    .reader-nav-label {
      font-size: 0.74rem;
      font-weight: 600;
      color: var(--text-muted);
    }

    .reader-nav-title {
      font-size: 0.86rem;
      font-weight: 650;
      line-height: 1.4;
      color: var(--text);
      display: -webkit-box;
      -webkit-line-clamp: 2;
      -webkit-box-orient: vertical;
      overflow: hidden;
    }

    .hidden {
      display: none !important;
    }

    .page-footer {
      margin-top: 32px;
      padding-top: 16px;
      border-top: 1px solid var(--border);
      text-align: center;
      font-size: 0.79rem;
      color: var(--text-muted);
    }

    .toast {
      position: fixed;
      left: 50%;
      bottom: 26px;
      transform: translateX(-50%) translateY(16px);
      background: var(--toast-bg);
      color: var(--toast-text);
      padding: 9px 18px;
      border-radius: 999px;
      font-size: 0.84rem;
      font-weight: 500;
      opacity: 0;
      pointer-events: none;
      transition: opacity 0.2s ease, transform 0.2s ease;
      z-index: 80;
      box-shadow: var(--shadow);
    }

    .toast.show {
      opacity: 1;
      transform: translateX(-50%) translateY(0);
    }

    @media (min-width: 640px) {
      .container {
        padding: 28px 22px 64px;
      }
      .site-title {
        font-size: 1.82rem;
      }
      .news-card {
        padding: 20px 22px 17px;
      }
      .reader-article {
        padding: 32px 34px 34px;
      }
      .reader-title {
        font-size: 1.62rem;
      }
    }
  </style>
</head>
<body>
  <!-- Primary Morning Briefing List View -->
  <main id="list-view" class="container">
    <header class="page-header">
      <div>
        <div class="eyebrow">DAILY BRIEFING · 晨读早报</div>
        <h1 class="site-title">{{ site_title }}</h1>
        <div class="meta-row">
          <span>{{ formatted_date }}</span>
          <span class="meta-dot">·</span>
          <span>共 {{ total_count }} 条精选</span>
          <span class="meta-dot">·</span>
          <span>约 {{ reading_minutes }} 分钟</span>
          {% if full_text_count > 0 %}
          <span class="meta-dot">·</span>
          <span>{{ full_text_count }} 篇含全文详读</span>
          {% endif %}
        </div>
      </div>
      <button type="button" id="theme-toggle" class="theme-toggle" aria-label="切换深浅色主题">🌓 主题</button>
    </header>

    <section class="highlight-card" aria-label="30秒核心导读">
      <div class="highlight-header">
        <h2 class="highlight-title">⚡ 30 秒今日核心导读</h2>
        <span class="highlight-tag">速览要点</span>
      </div>
      <ul class="highlight-list">
        {% for bullet in highlights %}
        <li>
          <span class="hl-num">{{ "%02d"|format(loop.index) }}</span>
          <span>{{ bullet }}</span>
        </li>
        {% endfor %}
      </ul>
    </section>

    <nav class="tab-bar" role="tablist" aria-label="板块筛选">
      <button type="button" class="tab-btn active" data-tab="all" role="tab" aria-selected="true">全部 ({{ total_count }})</button>
      <button type="button" class="tab-btn" data-tab="ai_tech" role="tab" aria-selected="false">AI 与科技 ({{ ai_items|length }})</button>
      <button type="button" class="tab-btn" data-tab="world_politics" role="tab" aria-selected="false">国内外要闻 ({{ world_items|length }})</button>
    </nav>

    {% if ai_items %}
    <section class="news-section" data-section="ai_tech">
      <h2 class="section-heading">
        <span class="section-heading-left"><span class="section-pill"></span>🤖 AI 与科技</span>
        <span class="section-count">{{ ai_items|length }} 篇</span>
      </h2>
      {% for item in ai_items %}
      <article class="news-card{% if item.has_full_text %} has-full{% endif %}" data-category="ai_tech">
        <div class="card-top">
          <div class="source-list">
            <span class="card-index">{{ "%02d"|format(item.display_index) }}</span>
            {% for src in item.sources %}
            <span class="source-badge">{{ src }}</span>
            {% endfor %}
          </div>
          {% if item.has_full_text %}
          <span class="full-badge">{% if item.is_translated %}译文全文{% else %}全文可读{% endif %}</span>
          {% endif %}
        </div>
        <h3>
          {% if item.has_full_text %}
          <a class="card-title-link" href="#{{ item.article_id }}" data-open-article="{{ item.article_id }}">{{ item.title }}</a>
          {% else %}
          {{ item.title }}
          {% endif %}
        </h3>
        <p class="news-summary">{{ item.summary }}</p>
        <div class="card-actions{% if not item.has_full_text %} compact{% endif %}">
          {% if item.has_full_text %}
          <a class="btn-read" href="#{{ item.article_id }}" data-open-article="{{ item.article_id }}">
            <span>阅读全文</span>
            <span class="btn-read-meta">· 约 {{ item.read_mins }} 分钟</span>
          </a>
          {% endif %}
          <button type="button" class="btn-copy" data-copy-url="{{ item.safe_url }}">复制原文链接</button>
        </div>
      </article>
      {% endfor %}
    </section>
    {% endif %}

    {% if world_items %}
    <section class="news-section" data-section="world_politics">
      <h2 class="section-heading">
        <span class="section-heading-left"><span class="section-pill"></span>🌍 国内外要闻</span>
        <span class="section-count">{{ world_items|length }} 篇</span>
      </h2>
      {% for item in world_items %}
      <article class="news-card{% if item.has_full_text %} has-full{% endif %}" data-category="world_politics">
        <div class="card-top">
          <div class="source-list">
            <span class="card-index">{{ "%02d"|format(item.display_index) }}</span>
            {% for src in item.sources %}
            <span class="source-badge">{{ src }}</span>
            {% endfor %}
          </div>
          {% if item.has_full_text %}
          <span class="full-badge">{% if item.is_translated %}译文全文{% else %}全文可读{% endif %}</span>
          {% endif %}
        </div>
        <h3>
          {% if item.has_full_text %}
          <a class="card-title-link" href="#{{ item.article_id }}" data-open-article="{{ item.article_id }}">{{ item.title }}</a>
          {% else %}
          {{ item.title }}
          {% endif %}
        </h3>
        <p class="news-summary">{{ item.summary }}</p>
        <div class="card-actions{% if not item.has_full_text %} compact{% endif %}">
          {% if item.has_full_text %}
          <a class="btn-read" href="#{{ item.article_id }}" data-open-article="{{ item.article_id }}">
            <span>阅读全文</span>
            <span class="btn-read-meta">· 约 {{ item.read_mins }} 分钟</span>
          </a>
          {% endif %}
          <button type="button" class="btn-copy" data-copy-url="{{ item.safe_url }}">复制原文链接</button>
        </div>
      </article>
      {% endfor %}
    </section>
    {% endif %}

    <footer class="page-footer">
      <div>生成时间：{{ generated_at }}</div>
    </footer>
  </main>

  <!-- Level-2 Full-Screen Article Reader View -->
  <section id="reader-view" class="reader-view hidden" aria-label="新闻全文阅读">
    <div class="reader-progress-track"><div id="reader-progress" class="reader-progress-bar"></div></div>
    <header class="reader-topbar">
      <div class="reader-topbar-inner">
        <button type="button" id="reader-back-top" class="btn-back">← 返回早报</button>
        <div class="reader-controls">
          <button type="button" class="font-btn" data-font-size="sm" aria-label="小字号">A-</button>
          <button type="button" class="font-btn active" data-font-size="md" aria-label="标准字号">A</button>
          <button type="button" class="font-btn" data-font-size="lg" aria-label="大字号">A+</button>
          <button type="button" id="reader-theme-toggle" class="theme-toggle" aria-label="切换深浅色主题">🌓</button>
        </div>
      </div>
    </header>

    <div class="reader-container">
      {% for item in full_text_items %}
      <article id="{{ item.article_id }}" class="reader-article hidden" data-reader-article="{{ item.article_id }}">
        <div class="reader-cat-row">
          <span class="reader-cat-pill{% if item.category == 'world_politics' %} world{% endif %}">
            {% if item.category == 'world_politics' %}🌍 国内外要闻{% else %}🤖 AI 与科技{% endif %}
          </span>
          {% if item.is_translated %}
          <span class="reader-trans-pill">AI 中文全文编译</span>
          {% endif %}
        </div>

        <h1 class="reader-title">{{ item.title }}</h1>

        <div class="reader-meta">
          {% for src in item.sources %}
          <span class="source-badge">{{ src }}</span>
          {% endfor %}
          <span>约 {{ item.char_count }} 字 · 阅读约 {{ item.read_mins }} 分钟</span>
        </div>

        <div class="reader-lead">
          <div class="reader-lead-label">核心摘要</div>
          <p>{{ item.summary }}</p>
        </div>

        <div class="reader-body">
          {% for para in item.full_paragraphs %}
          <p>{{ para }}</p>
          {% endfor %}
        </div>

        {% if item.orig_en_paragraphs %}
        <details class="orig-drawer">
          <summary>展开英文原文对照（共 {{ item.orig_en_paragraphs|length }} 段）</summary>
          <div class="orig-drawer-body">
            {% for en_para in item.orig_en_paragraphs %}
            <p>{{ en_para }}</p>
            {% endfor %}
          </div>
        </details>
        {% endif %}

        <div class="reader-footer-actions">
          <button type="button" class="btn-back" data-back-list="1">← 返回早报列表</button>
          <button type="button" class="btn-copy" data-copy-url="{{ item.safe_url }}">复制原文链接</button>
        </div>

        {% if item.prev_id or item.next_id %}
        <nav class="reader-nav-grid" aria-label="上下篇全文切换">
          {% if item.prev_id %}
          <button type="button" class="reader-nav-btn prev" data-open-article="{{ item.prev_id }}">
            <span class="reader-nav-label">← 上一篇全文</span>
            <span class="reader-nav-title">{{ item.prev_title }}</span>
          </button>
          {% else %}
          <div></div>
          {% endif %}
          {% if item.next_id %}
          <button type="button" class="reader-nav-btn next" data-open-article="{{ item.next_id }}">
            <span class="reader-nav-label">下一篇全文 →</span>
            <span class="reader-nav-title">{{ item.next_title }}</span>
          </button>
          {% else %}
          <div></div>
          {% endif %}
        </nav>
        {% endif %}
      </article>
      {% endfor %}
    </div>
  </section>

  <div id="toast" class="toast" role="status" aria-live="polite"></div>

  <script>
    (function () {
      var THEME_KEY = "daily-news-theme";
      var FONT_KEY = "daily-news-font";
      var root = document.documentElement;
      var toggleBtn = document.getElementById("theme-toggle");
      var readerToggleBtn = document.getElementById("reader-theme-toggle");
      var listView = document.getElementById("list-view");
      var readerView = document.getElementById("reader-view");
      var progressEl = document.getElementById("reader-progress");
      var toastEl = document.getElementById("toast");
      var toastTimer = null;
      var savedListScrollY = 0;
      var activeArticleId = null;

      function getStored(key) {
        try {
          return localStorage.getItem(key);
        } catch (e) {
          return null;
        }
      }

      function setStored(key, val) {
        try {
          localStorage.setItem(key, val);
        } catch (e) {
          /* ignore private WebView storage errors */
        }
      }

      function applyTheme(theme) {
        if (theme === "dark" || theme === "light") {
          root.setAttribute("data-theme", theme);
        } else {
          root.removeAttribute("data-theme");
        }
      }

      function toggleTheme() {
        var current = root.getAttribute("data-theme");
        var prefersDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
        var nextTheme = current ? (current === "dark" ? "light" : "dark") : (prefersDark ? "light" : "dark");
        applyTheme(nextTheme);
        setStored(THEME_KEY, nextTheme);
      }

      var savedTheme = getStored(THEME_KEY);
      if (savedTheme === "dark" || savedTheme === "light") {
        applyTheme(savedTheme);
      }

      if (toggleBtn) toggleBtn.addEventListener("click", toggleTheme);
      if (readerToggleBtn) readerToggleBtn.addEventListener("click", toggleTheme);

      /* Font size control inside reader */
      var fontBtns = document.querySelectorAll(".font-btn");
      function applyFontSize(size) {
        var valid = (size === "sm" || size === "md" || size === "lg") ? size : "md";
        root.setAttribute("data-font", valid);
        fontBtns.forEach(function (btn) {
          btn.classList.toggle("active", btn.getAttribute("data-font-size") === valid);
        });
      }

      var savedFont = getStored(FONT_KEY);
      if (savedFont) applyFontSize(savedFont);

      fontBtns.forEach(function (btn) {
        btn.addEventListener("click", function () {
          var size = btn.getAttribute("data-font-size") || "md";
          applyFontSize(size);
          setStored(FONT_KEY, size);
        });
      });

      function showToast(message) {
        if (!toastEl) return;
        toastEl.textContent = message;
        toastEl.classList.add("show");
        if (toastTimer) clearTimeout(toastTimer);
        toastTimer = setTimeout(function () {
          toastEl.classList.remove("show");
        }, 2000);
      }

      function fallbackCopy(text) {
        var ta = document.createElement("textarea");
        ta.value = text;
        ta.setAttribute("readonly", "");
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        ta.style.left = "-9999px";
        document.body.appendChild(ta);
        ta.select();
        ta.setSelectionRange(0, text.length);
        var ok = false;
        try {
          ok = document.execCommand("copy");
        } catch (e) {
          ok = false;
        }
        document.body.removeChild(ta);
        showToast(ok ? "已复制原文链接" : "复制失败，请手动复制");
      }

      /* Section Tabs */
      var tabButtons = document.querySelectorAll(".tab-btn");
      var sections = document.querySelectorAll(".news-section");
      var cards = document.querySelectorAll(".news-card");

      tabButtons.forEach(function (btn) {
        btn.addEventListener("click", function () {
          var tab = btn.getAttribute("data-tab") || "all";
          tabButtons.forEach(function (other) {
            var active = other === btn;
            other.classList.toggle("active", active);
            other.setAttribute("aria-selected", active ? "true" : "false");
          });
          sections.forEach(function (sec) {
            var secCat = sec.getAttribute("data-section");
            var visible = tab === "all" || secCat === tab;
            sec.classList.toggle("hidden", !visible);
            sec.hidden = !visible;
          });
          cards.forEach(function (card) {
            var cardCat = card.getAttribute("data-category");
            var visible = tab === "all" || cardCat === tab;
            card.classList.toggle("hidden", !visible);
            card.hidden = !visible;
          });
        });
      });

      /* Copy buttons */
      document.querySelectorAll(".btn-copy").forEach(function (btn) {
        btn.addEventListener("click", function () {
          var url = btn.getAttribute("data-copy-url") || "";
          if (!url || url === "#") {
            showToast("暂无可复制链接");
            return;
          }
          if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
            navigator.clipboard.writeText(url).then(function () {
              showToast("已复制原文链接");
            }).catch(function () {
              fallbackCopy(url);
            });
          } else {
            fallbackCopy(url);
          }
        });
      });

      /* Level-2 In-Page Reader Routing (#article-N) */
      var readerArticles = document.querySelectorAll(".reader-article");

      function updateProgress() {
        if (!activeArticleId || !progressEl) return;
        var docEl = document.documentElement;
        var scrollTop = window.pageYOffset || docEl.scrollTop || 0;
        var maxScroll = Math.max(1, docEl.scrollHeight - window.innerHeight);
        var pct = Math.min(100, Math.max(0, (scrollTop / maxScroll) * 100));
        progressEl.style.width = pct.toFixed(1) + "%";
      }

      window.addEventListener("scroll", updateProgress, { passive: true });

      function showReaderArticle(articleId, pushHash) {
        var target = document.getElementById(articleId);
        if (!target || !listView || !readerView) return false;

        if (!activeArticleId) {
          savedListScrollY = window.pageYOffset || document.documentElement.scrollTop || 0;
        }
        readerArticles.forEach(function (art) {
          var match = art.id === articleId;
          art.classList.toggle("hidden", !match);
          art.hidden = !match;
        });
        listView.classList.add("hidden");
        readerView.classList.remove("hidden");
        activeArticleId = articleId;

        if (pushHash) {
          try {
            history.pushState({ articleId: articleId }, "", "#" + articleId);
          } catch (e) {
            window.location.hash = articleId;
          }
        }
        window.scrollTo(0, 0);
        updateProgress();
        return true;
      }

      function closeReader(updateHistory) {
        if (!listView || !readerView) return;
        readerView.classList.add("hidden");
        listView.classList.remove("hidden");
        readerArticles.forEach(function (art) {
          art.classList.add("hidden");
          art.hidden = true;
        });
        activeArticleId = null;
        if (progressEl) progressEl.style.width = "0%";

        if (updateHistory && window.location.hash) {
          try {
            history.pushState(null, "", window.location.pathname + window.location.search);
          } catch (e) {
            window.location.hash = "";
          }
        }
        window.scrollTo(0, savedListScrollY);
      }

      document.querySelectorAll("[data-open-article]").forEach(function (el) {
        el.addEventListener("click", function (ev) {
          var targetId = el.getAttribute("data-open-article");
          if (targetId && showReaderArticle(targetId, true)) {
            ev.preventDefault();
          }
        });
      });

      var backTopBtn = document.getElementById("reader-back-top");
      if (backTopBtn) {
        backTopBtn.addEventListener("click", function () {
          closeReader(true);
        });
      }

      document.querySelectorAll("[data-back-list]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          closeReader(true);
        });
      });

      function syncFromLocationHash() {
        var rawHash = (window.location.hash || "").replace(/^#/, "");
        if (rawHash && rawHash.indexOf("article-") === 0 && document.getElementById(rawHash)) {
          showReaderArticle(rawHash, false);
        } else if (activeArticleId) {
          closeReader(false);
        }
      }

      window.addEventListener("popstate", syncFromLocationHash);
      window.addEventListener("hashchange", syncFromLocationHash);
      syncFromLocationHash();
    })();
  </script>
</body>
</html>
"""

_REDIRECT_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="refresh" content="0; url={{ target_url }}">
  <title>{{ site_title }} · {{ date_str }}</title>
  <style>
    body {
      margin: 0;
      padding: 40px 20px;
      font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif;
      text-align: center;
      color: #1e293b;
      background: #f6f5f0;
    }
    a {
      color: #1d4ed8;
      text-decoration: none;
      font-weight: 600;
    }
  </style>
</head>
<body>
  <p>正在跳转到最新早报（{{ date_str }}）…</p>
  <p><a href="{{ target_url }}">如果未自动跳转，请点击这里查看</a></p>
</body>
</html>
"""


def sanitize_http_url(url: str) -> str:
    """Allow only http:// or https:// URLs with a host; otherwise return '#'."""
    cleaned = (url or "").strip()
    if not cleaned:
        return "#"
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() in ("http", "https") and parsed.netloc:
        return cleaned
    return "#"


def _format_date_cn(date_str: str) -> str:
    try:
        parsed = date.fromisoformat(date_str)
        weekday = _WEEKDAYS_ZH[parsed.weekday()]
        return f"{parsed.year}年{parsed.month}月{parsed.day}日 · {weekday}"
    except ValueError:
        return date_str


def _prepare_item_context(item: Any, fallback_category: str, display_index: int) -> dict[str, Any]:
    raw_sources = getattr(item, "sources", None) or []
    sources = [str(s) for s in raw_sources if str(s).strip()]

    effective_url = getattr(item, "resolved_url", None) or getattr(item, "url", "")
    safe_url = sanitize_http_url(str(effective_url or ""))

    raw_full_paras = getattr(item, "full_text_paragraphs", None) or []
    full_paragraphs = [str(p).strip() for p in raw_full_paras if str(p).strip()]
    has_full_text = bool(getattr(item, "has_full_text", False) and full_paragraphs)

    raw_orig_en = getattr(item, "original_en_paragraphs", None) or []
    orig_en_paragraphs = [str(p).strip() for p in raw_orig_en if str(p).strip()]
    is_translated = bool(getattr(item, "is_translated_full_text", False))

    char_count = sum(len(p) for p in full_paragraphs)
    read_mins = max(1, round(char_count / 420)) if char_count > 0 else 1

    return {
        "article_id": f"article-{display_index}",
        "display_index": display_index,
        "title": str(getattr(item, "title", "")),
        "summary": str(getattr(item, "summary", "")),
        "category": str(getattr(item, "category", fallback_category) or fallback_category),
        "sources": sources,
        "safe_url": safe_url,
        "has_full_text": has_full_text,
        "full_paragraphs": full_paragraphs,
        "orig_en_paragraphs": orig_en_paragraphs if is_translated else [],
        "is_translated": is_translated,
        "char_count": char_count,
        "read_mins": read_mins,
        "prev_id": None,
        "prev_title": "",
        "next_id": None,
        "next_title": "",
    }


def render_report_html(report: CuratedReport, *, site_title: str = "每日早报") -> str:
    """Render a self-contained single-page daily news report HTML with in-page Level-2 reader."""
    ai_items: list[dict[str, Any]] = []
    world_items: list[dict[str, Any]] = []
    idx = 1

    for raw_ai in report.ai_tech or []:
        ai_items.append(_prepare_item_context(raw_ai, "ai_tech", idx))
        idx += 1

    for raw_wp in report.world_politics or []:
        world_items.append(_prepare_item_context(raw_wp, "world_politics", idx))
        idx += 1

    full_text_items = [it for it in (ai_items + world_items) if it["has_full_text"]]
    for pos, ft_item in enumerate(full_text_items):
        if pos > 0:
            ft_item["prev_id"] = full_text_items[pos - 1]["article_id"]
            ft_item["prev_title"] = full_text_items[pos - 1]["title"]
        if pos + 1 < len(full_text_items):
            ft_item["next_id"] = full_text_items[pos + 1]["article_id"]
            ft_item["next_title"] = full_text_items[pos + 1]["title"]

    highlights = [str(h) for h in (report.highlights or []) if str(h).strip()]
    total_count = len(ai_items) + len(world_items)

    template = _JINJA_ENV.from_string(_REPORT_HTML_TEMPLATE)
    return template.render(
        site_title=site_title,
        date_str=report.date_str,
        formatted_date=_format_date_cn(report.date_str),
        reading_minutes=report.reading_minutes,
        generated_at=report.generated_at,
        highlights=highlights,
        ai_items=ai_items,
        world_items=world_items,
        full_text_items=full_text_items,
        full_text_count=len(full_text_items),
        total_count=total_count,
    )


def _render_redirect_html(*, site_title: str, date_str: str, target_url: str) -> str:
    template = _JINJA_ENV.from_string(_REDIRECT_HTML_TEMPLATE)
    return template.render(
        site_title=site_title,
        date_str=date_str,
        target_url=target_url,
    )


def write_report_files(
    report: CuratedReport,
    html_content: str,
    output_dir: str | Path,
    *,
    site_title: str = "每日早报",
    write_root_index: Path | None = None,
) -> Path:
    """Write dated report HTML, directory index redirect, and optional root redirect."""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    report_path = out_dir / f"{report.date_str}.html"
    report_path.write_text(html_content, encoding="utf-8")

    dir_index_path = out_dir / "index.html"
    dir_index_html = _render_redirect_html(
        site_title=site_title,
        date_str=report.date_str,
        target_url=f"./{report.date_str}.html",
    )
    dir_index_path.write_text(dir_index_html, encoding="utf-8")

    if write_root_index is not None:
        root_index_path = Path(write_root_index)
        root_index_path.parent.mkdir(parents=True, exist_ok=True)
        root_index_html = _render_redirect_html(
            site_title=site_title,
            date_str=report.date_str,
            target_url=f"./reports/{report.date_str}.html",
        )
        root_index_path.write_text(root_index_html, encoding="utf-8")

    return report_path
