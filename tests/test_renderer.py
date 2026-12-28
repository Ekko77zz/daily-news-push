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
            resolved_url=None,
            has_full_text=True,
            full_text_paragraphs=[
                "第一段完整编译正文：多家研究机构今日正式公布新一代稀疏注意力架构，在长文本场景下大幅降低显存开销。",
                "第二段完整编译正文：基准测试显示，新方案在保持推理精度的同时将吞吐量提升两倍以上，适合企业私有化与端侧部署。",
            ],
            original_en_paragraphs=[
                "Paragraph 1 original English text covering the sparse attention architecture release.",
                "Paragraph 2 original English text detailing benchmark throughput gains.",
            ],
            is_translated_full_text=True,
        ),
        SimpleNamespace(
            title="反爬付费墙无正文条目隐藏阅读全文按钮验证",
            summary="验证当目标站点触发反爬或付费墙未提取到完整正文时，卡片不显示阅读全文或查看原文按钮，同时拦截非法协议链接。",
            category="ai_tech",
            sources=["IT之家"],
            url="javascript:alert(1)",
            has_full_text=False,
            full_text_paragraphs=[],
        ),
    ]
    world_items = [
        SimpleNamespace(
            title="多国央行召开季度货币政策协调会议",
            summary="与会各方围绕通胀走势与跨境支付互联互通交换意见，并重申维持金融市场流动性稳定。",
            category="world_politics",
            sources=["BBC World", "联合早报"],
            url="https://news.google.com/rss/articles/CBMi123",
            resolved_url="https://example.com/world-1-decoded",
            has_full_text=True,
            full_text_paragraphs=[
                "完整中文报道第一段：多国央行行长与财政部门代表本周举行季度政策协调会议，重点评估全球通胀回落节奏。",
                "完整中文报道第二段：会议联合声明指出，将继续推进跨境支付基础设施互联互通并保持市场流动性充裕。",
            ],
            original_en_paragraphs=[],
            is_translated_full_text=False,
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


def test_render_report_html_is_self_contained_with_inpage_reader_and_paywall_hide() -> None:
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
    assert "2 篇含全文详读" in html
    assert "⚡ 30 秒今日核心导读" in html
    assert "大模型推理显存开销进一步下降" in html

    tab_buttons = soup.select(".tab-btn")
    assert [btn.get("data-tab") for btn in tab_buttons] == ["all", "ai_tech", "world_politics"]
    assert "全部" in tab_buttons[0].get_text()
    assert "AI 与科技" in tab_buttons[1].get_text()
    assert "国内外要闻" in tab_buttons[2].get_text()

    # Cards: 3 total cards, ONLY the 2 full-text cards render a.btn-read pointing to #article-1 and #article-3
    cards = soup.select("article.news-card")
    assert len(cards) == 3
    assert cards[0].select_one("a.btn-read") is not None
    assert cards[1].select_one("a.btn-read") is None  # anti-scrape/paywall item hides button!
    actions_text_card1 = cards[1].select_one(".card-actions").get_text()
    assert "查看原文" not in actions_text_card1
    assert "阅读原文" not in actions_text_card1
    assert "阅读全文" not in actions_text_card1
    assert cards[2].select_one("a.btn-read") is not None

    read_links = [a.get("href") for a in soup.select("article.news-card a.btn-read")]
    assert read_links == ["#article-1", "#article-3"]

    # Level-2 in-page reader articles exist for article-1 and article-3 (and NOT article-2)
    reader_articles = soup.select("#reader-view article.reader-article")
    assert [art.get("id") for art in reader_articles] == ["article-1", "article-3"]
    assert "第一段完整编译正文" in reader_articles[0].get_text()
    assert "展开英文原文对照" in reader_articles[0].get_text()
    assert "Paragraph 1 original English text" in reader_articles[0].get_text()
    assert "完整中文报道第一段" in reader_articles[1].get_text()

    # Copy buttons use resolved_url when present and sanitize javascript: URLs
    card_copy_urls = [b.get("data-copy-url") for b in soup.select("article.news-card button.btn-copy")]
    assert card_copy_urls == [
        "https://example.com/ai-1",
        "#",
        "https://example.com/world-1-decoded",
    ]
    assert "<测试转义>" not in html
    assert "&lt;测试转义&gt;" in html

    # Inline script clipboard + fallback + localStorage + hash routing
    inline_js = "\n".join(s.get_text() for s in soup.find_all("script"))
    assert "navigator.clipboard" in inline_js
    assert 'document.execCommand("copy")' in inline_js
    assert "localStorage" in inline_js
    assert "showReaderArticle" in inline_js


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
    assert "url=./2026-12-28.html" in dir_index
    assert 'href="./2026-12-28.html"' in dir_index

    root_html = root_index.read_text(encoding="utf-8")
    assert "url=./reports/2026-12-28.html" in root_html
    assert 'href="./reports/2026-12-28.html"' in root_html
