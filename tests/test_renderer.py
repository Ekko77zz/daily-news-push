from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from bs4 import BeautifulSoup

from src.renderer import render_report_html, sanitize_http_url, write_report_files


def _sample_report() -> SimpleNamespace:
    ai_items = [
        SimpleNamespace(
            title="大模型推理成本再降一半 <测试转义>",
            summary="多家研究机构联合发布新一代稀疏注意力推理方案，显存占用显著降低。预计将加速端侧 AI 应用落地。",
            category="ai_tech",
            sources=["OpenAI News", "机器之心"],
            url="https://example.com/ai-1",
        ),
        SimpleNamespace(
            title="可疑链接拦截验证",
            summary="验证非 HTTP 协议链接不会直接渲染到页面交互元素中。",
            category="ai_tech",
            sources=["IT之家"],
            url="javascript:alert(1)",
        ),
    ]
    world_items = [
        SimpleNamespace(
            title="多国央行召开季度货币政策协调会议",
            summary="与会各方围绕通胀走势与跨境支付互联互通交换意见，并重申维持金融市场流动性稳定。",
            category="world_politics",
            sources=["BBC World", "联合早报"],
            url="https://example.com/world-1",
        )
    ]
    return SimpleNamespace(
        date_str="2026-12-28",
        highlights=[
            "大模型推理显存开销进一步下降，端侧部署门槛继续走低。",
            "多国央行就跨境支付与流动性稳定达成阶段性协调。",
            "芯片供应链迎来新一轮先进封装产能扩建。",
        ],
        ai_tech=ai_items,
        world_politics=world_items,
        reading_minutes=4,
        generated_at="2026-12-28T08:40:00+08:00",
    )


def test_sanitize_http_url() -> None:
    assert sanitize_http_url("https://example.com/a?b=1") == "https://example.com/a?b=1"
    assert sanitize_http_url("http://example.com/news") == "http://example.com/news"
    assert sanitize_http_url("javascript:alert(1)") == "#"
    assert sanitize_http_url("ftp://files.example.com/a") == "#"
    assert sanitize_http_url("") == "#"


def test_render_report_html_is_self_contained_and_feature_complete() -> None:
    report = _sample_report()
    html = render_report_html(report, site_title="每日早报")
    soup = BeautifulSoup(html, "html.parser")

    # Zero external stylesheet/script/font CDN URLs
    assert soup.find("link") is None
    for script in soup.find_all("script"):
        assert not script.get("src")
    for style in soup.find_all("style"):
        style_text = style.get_text()
        assert "@import" not in style_text.lower()
        assert "http://" not in style_text.lower()
        assert "https://" not in style_text.lower()

    # Theme CSS and toggle
    full_css = "\n".join(s.get_text() for s in soup.find_all("style"))
    assert "@media (prefers-color-scheme: dark)" in full_css
    assert ':root:not([data-theme="light"])' in full_css
    assert ':root[data-theme="dark"]' in full_css
    assert ':root[data-theme="light"]' in full_css
    assert soup.find(id="theme-toggle") is not None

    # Header, highlights, tabs
    assert "每日早报" in html
    assert "2026年12月28日" in html
    assert "约 4 分钟" in html
    assert "⚡ 30 秒今日核心导读" in html
    assert "大模型推理显存开销进一步下降" in html

    tab_buttons = soup.select(".tab-btn")
    assert [btn.get("data-tab") for btn in tab_buttons] == ["all", "ai_tech", "world_politics"]
    assert "全部" in tab_buttons[0].get_text()
    assert "AI 与科技" in tab_buttons[1].get_text()
    assert "国内外要闻" in tab_buttons[2].get_text()

    # Cards, multi-source badges, links, copy buttons, escaping & URL sanitization
    cards = soup.select("article.news-card")
    assert len(cards) == 3
    badges = [b.get_text(strip=True) for b in soup.select(".source-badge")]
    assert "OpenAI News" in badges
    assert "机器之心" in badges
    assert "BBC World" in badges
    assert "联合早报" in badges

    read_links = [a.get("href") for a in soup.select("a.btn-read")]
    assert read_links == ["https://example.com/ai-1", "#", "https://example.com/world-1"]

    copy_urls = [b.get("data-copy-url") for b in soup.select("button.btn-copy")]
    assert copy_urls == ["https://example.com/ai-1", "#", "https://example.com/world-1"]
    assert "<测试转义>" not in html  # escaped by Jinja2
    assert "&lt;测试转义&gt;" in html

    # Inline script clipboard + fallback + localStorage guard
    inline_js = "\n".join(s.get_text() for s in soup.find_all("script"))
    assert "navigator.clipboard" in inline_js
    assert 'document.execCommand("copy")' in inline_js
    assert "localStorage" in inline_js


def test_write_report_files_outputs_dated_dir_index_and_root_index(tmp_path: Path) -> None:
    report = _sample_report()
    html = render_report_html(report)
    reports_dir = tmp_path / "reports"
    root_index = tmp_path / "_site" / "index.html"

    written = write_report_files(
        report,
        html,
        reports_dir,
        site_title="每日早报",
        write_root_index=root_index,
    )

    assert written == reports_dir / "2026-12-28.html"
    assert written.read_text(encoding="utf-8") == html

    dir_index = (reports_dir / "index.html").read_text(encoding="utf-8")
    assert 'url=./2026-12-28.html' in dir_index
    assert 'href="./2026-12-28.html"' in dir_index

    root_html = root_index.read_text(encoding="utf-8")
    assert 'url=./reports/2026-12-28.html' in root_html
    assert 'href="./reports/2026-12-28.html"' in root_html
