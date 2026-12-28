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
      --bg: #f5f7fb;
      --surface: #ffffff;
      --surface-muted: #eef2f7;
      --text: #0f172a;
      --text-secondary: #475569;
      --border: #e2e8f0;
      --accent: #2563eb;
      --accent-soft: #eff6ff;
      --accent-strong: #1d4ed8;
      --highlight-bg: linear-gradient(135deg, #eff6ff 0%, #f5f3ff 100%);
      --highlight-border: #bfdbfe;
      --badge-bg: #eef2ff;
      --badge-text: #3730a3;
      --btn-bg: #f8fafc;
      --btn-hover: #e2e8f0;
      --toast-bg: rgba(15, 23, 42, 0.92);
      --toast-text: #f8fafc;
      --shadow: 0 2px 12px rgba(15, 23, 42, 0.06);
    }

    @media (prefers-color-scheme: dark) {
      :root:not([data-theme="light"]) {
        --bg: #0b1120;
        --surface: #131c31;
        --surface-muted: #1b2640;
        --text: #f1f5f9;
        --text-secondary: #94a3b8;
        --border: #253352;
        --accent: #60a5fa;
        --accent-soft: rgba(59, 130, 246, 0.16);
        --accent-strong: #93c5fd;
        --highlight-bg: linear-gradient(135deg, rgba(37, 99, 235, 0.16) 0%, rgba(124, 58, 237, 0.16) 100%);
        --highlight-border: #2c4a82;
        --badge-bg: rgba(99, 102, 241, 0.22);
        --badge-text: #c7d2fe;
        --btn-bg: #1b2640;
        --btn-hover: #253352;
        --toast-bg: rgba(241, 245, 249, 0.94);
        --toast-text: #0f172a;
        --shadow: 0 4px 18px rgba(0, 0, 0, 0.35);
      }
    }

    :root[data-theme="dark"] {
      --bg: #0b1120;
      --surface: #131c31;
      --surface-muted: #1b2640;
      --text: #f1f5f9;
      --text-secondary: #94a3b8;
      --border: #253352;
      --accent: #60a5fa;
      --accent-soft: rgba(59, 130, 246, 0.16);
      --accent-strong: #93c5fd;
      --highlight-bg: linear-gradient(135deg, rgba(37, 99, 235, 0.16) 0%, rgba(124, 58, 237, 0.16) 100%);
      --highlight-border: #2c4a82;
      --badge-bg: rgba(99, 102, 241, 0.22);
      --badge-text: #c7d2fe;
      --btn-bg: #1b2640;
      --btn-hover: #253352;
      --toast-bg: rgba(241, 245, 249, 0.94);
      --toast-text: #0f172a;
      --shadow: 0 4px 18px rgba(0, 0, 0, 0.35);
    }

    :root[data-theme="light"] {
      --bg: #f5f7fb;
      --surface: #ffffff;
      --surface-muted: #eef2f7;
      --text: #0f172a;
      --text-secondary: #475569;
      --border: #e2e8f0;
      --accent: #2563eb;
      --accent-soft: #eff6ff;
      --accent-strong: #1d4ed8;
      --highlight-bg: linear-gradient(135deg, #eff6ff 0%, #f5f3ff 100%);
      --highlight-border: #bfdbfe;
      --badge-bg: #eef2ff;
      --badge-text: #3730a3;
      --btn-bg: #f8fafc;
      --btn-hover: #e2e8f0;
      --toast-bg: rgba(15, 23, 42, 0.92);
      --toast-text: #f8fafc;
      --shadow: 0 2px 12px rgba(15, 23, 42, 0.06);
    }

    * {
      box-sizing: border-box;
    }

    html, body {
      margin: 0;
      padding: 0;
      background-color: var(--bg);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Segoe UI", Roboto, sans-serif;
      line-height: 1.65;
      -webkit-font-smoothing: antialiased;
    }

    .container {
      max-width: 760px;
      margin: 0 auto;
      padding: 16px 14px 48px;
    }

    .page-header {
      display: flex;
      align-items: flex-start;
      justify-content: space-between;
      gap: 12px;
      padding: 8px 2px 14px;
    }

    .site-title {
      margin: 0;
      font-size: 1.45rem;
      font-weight: 700;
      letter-spacing: -0.01em;
      color: var(--text);
    }

    .meta-row {
      margin-top: 6px;
      display: flex;
      flex-wrap: wrap;
      gap: 8px 12px;
      font-size: 0.85rem;
      color: var(--text-secondary);
    }

    .theme-toggle {
      flex-shrink: 0;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text);
      border-radius: 999px;
      padding: 6px 12px;
      font-size: 0.82rem;
      font-weight: 500;
      cursor: pointer;
      box-shadow: var(--shadow);
    }

    .theme-toggle:hover {
      background: var(--surface-muted);
    }

    .highlight-card {
      background: var(--highlight-bg);
      border: 1px solid var(--highlight-border);
      border-radius: 16px;
      padding: 16px 18px;
      margin-bottom: 16px;
      box-shadow: var(--shadow);
    }

    .highlight-title {
      margin: 0 0 10px;
      font-size: 1.02rem;
      font-weight: 700;
      color: var(--accent-strong);
    }

    .highlight-list {
      margin: 0;
      padding-left: 18px;
    }

    .highlight-list li {
      margin-bottom: 6px;
      font-size: 0.94rem;
      color: var(--text);
    }

    .highlight-list li:last-child {
      margin-bottom: 0;
    }

    .tab-bar {
      position: sticky;
      top: 0;
      z-index: 20;
      display: flex;
      gap: 8px;
      padding: 10px 4px;
      margin: 0 -4px 14px;
      background: var(--bg);
      border-bottom: 1px solid var(--border);
      overflow-x: auto;
      -webkit-overflow-scrolling: touch;
    }

    .tab-btn {
      flex: 1 0 auto;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text-secondary);
      border-radius: 999px;
      padding: 8px 14px;
      font-size: 0.88rem;
      font-weight: 600;
      cursor: pointer;
      white-space: nowrap;
      transition: background-color 0.15s ease, color 0.15s ease, border-color 0.15s ease;
    }

    .tab-btn.active {
      background: var(--accent);
      border-color: var(--accent);
      color: #ffffff;
    }

    .news-section {
      margin-bottom: 22px;
    }

    .section-heading {
      margin: 8px 2px 12px;
      font-size: 1.05rem;
      font-weight: 700;
      color: var(--text);
      display: flex;
      align-items: center;
      gap: 6px;
    }

    .news-card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 15px 16px;
      margin-bottom: 12px;
      box-shadow: var(--shadow);
    }

    .news-card h3 {
      margin: 0 0 8px;
      font-size: 1.04rem;
      font-weight: 700;
      line-height: 1.45;
      color: var(--text);
    }

    .news-summary {
      margin: 0 0 11px;
      font-size: 0.93rem;
      color: var(--text-secondary);
    }

    .source-list {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      margin-bottom: 12px;
    }

    .source-badge {
      display: inline-block;
      background: var(--badge-bg);
      color: var(--badge-text);
      border-radius: 6px;
      padding: 2px 8px;
      font-size: 0.76rem;
      font-weight: 600;
    }

    .card-actions {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      align-items: center;
    }

    .btn-read,
    .btn-copy {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      border-radius: 8px;
      padding: 7px 12px;
      font-size: 0.83rem;
      font-weight: 600;
      text-decoration: none;
      cursor: pointer;
    }

    .btn-read {
      background: var(--accent-soft);
      color: var(--accent-strong);
      border: 1px solid transparent;
    }

    .btn-copy {
      background: var(--btn-bg);
      color: var(--text);
      border: 1px solid var(--border);
    }

    .btn-copy:hover {
      background: var(--btn-hover);
    }

    .hidden {
      display: none !important;
    }

    .page-footer {
      margin-top: 28px;
      padding-top: 14px;
      border-top: 1px solid var(--border);
      text-align: center;
      font-size: 0.78rem;
      color: var(--text-secondary);
    }

    .toast {
      position: fixed;
      left: 50%;
      bottom: 24px;
      transform: translateX(-50%) translateY(16px);
      background: var(--toast-bg);
      color: var(--toast-text);
      padding: 9px 16px;
      border-radius: 999px;
      font-size: 0.84rem;
      font-weight: 500;
      opacity: 0;
      pointer-events: none;
      transition: opacity 0.2s ease, transform 0.2s ease;
      z-index: 50;
    }

    .toast.show {
      opacity: 1;
      transform: translateX(-50%) translateY(0);
    }

    @media (min-width: 640px) {
      .container {
        padding: 24px 20px 56px;
      }
      .site-title {
        font-size: 1.65rem;
      }
      .news-card {
        padding: 18px 20px;
      }
    }
  </style>
</head>
<body>
  <main class="container">
    <header class="page-header">
      <div>
        <h1 class="site-title">{{ site_title }}</h1>
        <div class="meta-row">
          <span>{{ formatted_date }}</span>
          <span>共 {{ total_count }} 条精选</span>
          <span>约 {{ reading_minutes }} 分钟</span>
        </div>
      </div>
      <button type="button" id="theme-toggle" class="theme-toggle" aria-label="切换深浅色主题">🌓 主题</button>
    </header>

    <section class="highlight-card" aria-label="30秒核心导读">
      <h2 class="highlight-title">⚡ 30 秒今日核心导读</h2>
      <ul class="highlight-list">
        {% for bullet in highlights %}
        <li>{{ bullet }}</li>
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
      <h2 class="section-heading">🤖 AI 与科技</h2>
      {% for item in ai_items %}
      <article class="news-card" data-category="ai_tech">
        <h3>{{ item.title }}</h3>
        <p class="news-summary">{{ item.summary }}</p>
        <div class="source-list">
          {% for src in item.sources %}
          <span class="source-badge">{{ src }}</span>
          {% endfor %}
        </div>
        <div class="card-actions">
          <a class="btn-read" href="{{ item.safe_url }}" target="_blank" rel="noopener noreferrer">阅读原文</a>
          <button type="button" class="btn-copy" data-copy-url="{{ item.safe_url }}">复制原文链接</button>
        </div>
      </article>
      {% endfor %}
    </section>
    {% endif %}

    {% if world_items %}
    <section class="news-section" data-section="world_politics">
      <h2 class="section-heading">🌍 国内外要闻</h2>
      {% for item in world_items %}
      <article class="news-card" data-category="world_politics">
        <h3>{{ item.title }}</h3>
        <p class="news-summary">{{ item.summary }}</p>
        <div class="source-list">
          {% for src in item.sources %}
          <span class="source-badge">{{ src }}</span>
          {% endfor %}
        </div>
        <div class="card-actions">
          <a class="btn-read" href="{{ item.safe_url }}" target="_blank" rel="noopener noreferrer">阅读原文</a>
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

  <div id="toast" class="toast" role="status" aria-live="polite"></div>

  <script>
    (function () {
      var THEME_KEY = "daily-news-theme";
      var root = document.documentElement;
      var toggleBtn = document.getElementById("theme-toggle");
      var toastEl = document.getElementById("toast");
      var toastTimer = null;

      function getStoredTheme() {
        try {
          return localStorage.getItem(THEME_KEY);
        } catch (e) {
          return null;
        }
      }

      function saveStoredTheme(theme) {
        try {
          localStorage.setItem(THEME_KEY, theme);
        } catch (e) {
          /* ignore storage errors in private WebViews */
        }
      }

      function applyTheme(theme) {
        if (theme === "dark" || theme === "light") {
          root.setAttribute("data-theme", theme);
        } else {
          root.removeAttribute("data-theme");
        }
      }

      var savedTheme = getStoredTheme();
      if (savedTheme === "dark" || savedTheme === "light") {
        applyTheme(savedTheme);
      }

      if (toggleBtn) {
        toggleBtn.addEventListener("click", function () {
          var current = root.getAttribute("data-theme");
          var prefersDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
          var nextTheme = current ? (current === "dark" ? "light" : "dark") : (prefersDark ? "light" : "dark");
          applyTheme(nextTheme);
          saveStoredTheme(nextTheme);
        });
      }

      function showToast(message) {
        if (!toastEl) return;
        toastEl.textContent = message;
        toastEl.classList.add("show");
        if (toastTimer) {
          clearTimeout(toastTimer);
        }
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
      background: #f8fafc;
    }
    a {
      color: #2563eb;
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


def _prepare_item_context(item: Any, fallback_category: str) -> dict[str, Any]:
    raw_sources = getattr(item, "sources", None) or []
    sources = [str(s) for s in raw_sources if str(s).strip()]
    return {
        "title": str(getattr(item, "title", "")),
        "summary": str(getattr(item, "summary", "")),
        "category": str(getattr(item, "category", fallback_category) or fallback_category),
        "sources": sources,
        "safe_url": sanitize_http_url(str(getattr(item, "url", ""))),
    }


def render_report_html(report: CuratedReport, *, site_title: str = "每日早报") -> str:
    """Render a self-contained single-page daily news report HTML without external assets."""
    ai_items = [_prepare_item_context(item, "ai_tech") for item in (report.ai_tech or [])]
    world_items = [
        _prepare_item_context(item, "world_politics") for item in (report.world_politics or [])
    ]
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
