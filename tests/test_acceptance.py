"""Black-box acceptance tests for daily-news-push against SPEC.md and ORIGINAL_REQUEST.md."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import yaml
from bs4 import BeautifulSoup

from src import main as main_mod
from src.config_loader import load_config
from src.curator import GeminiInteractionsDriver, curate_articles
from src.dedup import deduplicate_articles, load_history, merge_history_with_report, save_history
from src.fetcher import fetch_all_sources
from src.notifier import send_daily_report
from src.renderer import render_report_html, write_report_files

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _build_rss_feed(title: str, entries: list[tuple[str, str, str, datetime]]) -> bytes:
    items_xml = []
    for item_title, link, desc, pub_dt in entries:
        pub_rfc822 = format_datetime(pub_dt)
        items_xml.append(
            f"""
            <item>
              <title>{item_title}</title>
              <link>{link}</link>
              <description>{desc}</description>
              <pubDate>{pub_rfc822}</pubDate>
            </item>
            """
        )
    xml_doc = f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0">
      <channel>
        <title>{title}</title>
        <link>https://example.com/</link>
        <description>{title} feed</description>
        {''.join(items_xml)}
      </channel>
    </rss>
    """
    return xml_doc.encode("utf-8")


def test_acceptance_config_yaml_loads_both_categories_and_helium_model() -> None:
    app_config, _ = load_config(PROJECT_ROOT / "config.yaml", env={})

    assert app_config.ai.provider == "gemini"
    assert app_config.ai.gemini_model == "gemini-helium"

    categories = {src.category for src in app_config.sources if src.enabled}
    assert categories == {"ai_tech", "world_politics"}
    assert sum(1 for src in app_config.sources if src.enabled and src.category == "ai_tech") >= 5
    assert sum(1 for src in app_config.sources if src.enabled and src.category == "world_politics") >= 3

    assert app_config.filters.total_min == 12
    assert app_config.filters.total_max == 18
    assert app_config.wechat.max_field_chars <= 18


def test_acceptance_github_workflow_schedule_deploy_history_and_cli_flags() -> None:
    workflow_path = PROJECT_ROOT / ".github" / "workflows" / "daily_news.yml"
    raw_text = workflow_path.read_text(encoding="utf-8")
    parsed = yaml.safe_load(raw_text)
    assert isinstance(parsed, dict)

    # PyYAML 1.1 parses unquoted `on:` as boolean True
    on_section = parsed.get("on") if "on" in parsed else parsed.get(True)
    assert isinstance(on_section, dict)

    schedule_list = on_section.get("schedule")
    assert isinstance(schedule_list, list)
    crons = [entry.get("cron") for entry in schedule_list if isinstance(entry, dict)]
    assert "40 0 * * *" in crons
    assert "workflow_dispatch" in on_section

    jobs = parsed.get("jobs", {})
    assert "daily-news" in jobs
    steps = jobs["daily-news"].get("steps", [])
    uses_list = [s.get("uses", "") for s in steps if isinstance(s, dict)]
    assert any(u.startswith("peaceiris/actions-gh-pages@v4") for u in uses_list)

    run_commands = "\n".join(str(s.get("run", "")) for s in steps if isinstance(s, dict))
    assert "seen_history.json" in run_commands
    assert "--notify-only" in run_commands
    assert "--alert-only" in run_commands

    # Guard against bare `inputs.*` context which throws "Unrecognized named-value: 'inputs'" on `schedule` events!
    assert not re.search(r"(?<!event\.)\binputs\.[A-Za-z_]", raw_text)


def test_acceptance_readme_covers_wechat_template_gemini_and_secrets() -> None:
    readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")

    # WeChat test account onboarding
    assert "接口测试号" in readme or "测试号" in readme
    assert "mp.weixin.qq.com" in readme
    assert "扫码" in readme

    # Exact 4-field WeChat template syntax
    for placeholder in (
        "{{date.DATA}}",
        "{{tech_top.DATA}}",
        "{{world_top.DATA}}",
        "{{summary.DATA}}",
    ):
        assert placeholder in readme

    # Gemini API Key & GitHub Secrets
    assert "GEMINI_API_KEY" in readme
    assert "aistudio.google.com" in readme
    for secret_name in (
        "WECHAT_APP_ID",
        "WECHAT_APP_SECRET",
        "WECHAT_OPENID",
        "WECHAT_TEMPLATE_ID",
    ):
        assert secret_name in readme


@pytest.mark.asyncio
async def test_acceptance_end_to_end_mocked_pipeline_outputs_compliant_html_and_wechat_payload(
    tmp_path: Path,
) -> None:
    now_utc = datetime(2026, 12, 28, 0, 40, tzinfo=timezone.utc)
    recent_dt = now_utc - timedelta(hours=2)

    ai_entries = [
        (
            f"AI Breakthrough Model Release #{i}",
            f"https://tech.example.com/ai-{i}?utm_source=rss",
            f"<p>Major AI model milestone #{i} improves reasoning efficiency and lowers inference cost.</p>",
            recent_dt - timedelta(minutes=i * 10),
        )
        for i in range(1, 9)
    ]
    world_entries = [
        (
            f"Global Policy Summit Update #{i}",
            f"https://world.example.com/policy-{i}?fbclid=abc{i}",
            f"<p>Central banks and trade officials announced policy coordination update #{i}.</p>",
            recent_dt - timedelta(minutes=i * 10),
        )
        for i in range(1, 8)
    ]

    ai_feed_bytes = _build_rss_feed("Mock AI Feed", ai_entries)
    world_feed_bytes = _build_rss_feed("Mock World Feed", world_entries)

    cfg = {
        "site_title": "每日早报",
        "pages_base_url": "https://demo.github.io/daily-news-push",
        "history_file": str(tmp_path / "data" / "seen_history.json"),
        "reports_dir": str(tmp_path / "reports"),
        "schedule": {
            "timezone": "Asia/Shanghai",
            "target_push_time": "09:00:00",
            "lookback_hours": 36,
            "max_wait_minutes": 35,
            "page_poll_timeout_seconds": 30,
            "page_poll_interval_seconds": 5,
        },
        "filters": {
            "ai_tech_min": 7,
            "ai_tech_max": 9,
            "world_politics_min": 6,
            "world_politics_max": 9,
            "total_min": 12,
            "total_max": 18,
            "dedup_days": 7,
            "title_similarity_threshold": 0.78,
            "max_items_per_source": 15,
            "blocked_keywords": ["优惠券"],
            "focus_keywords": ["AI", "政策"],
        },
        "ai": {
            "provider": "gemini",
            "gemini_model": "gemini-helium",
            "timeout_seconds": 30.0,
            "max_retries": 0,
            "temperature": 0.2,
        },
        "wechat": {
            "api_base": "https://api.weixin.qq.com",
            "max_field_chars": 18,
            "request_timeout_seconds": 10.0,
        },
        "sources": [
            {
                "name": "Mock AI Source",
                "url": "https://tech.example.com/rss.xml",
                "category": "ai_tech",
                "lang": "en",
                "weight": 1.5,
                "enabled": True,
            },
            {
                "name": "Mock World Source",
                "url": "https://world.example.com/rss.xml",
                "category": "world_politics",
                "lang": "en",
                "weight": 1.4,
                "enabled": True,
            },
        ],
    }
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")

    env = {
        "GEMINI_API_KEY": "fake-gemini-key",
        "WECHAT_APP_ID": "wx-appid",
        "WECHAT_APP_SECRET": "wx-secret",
        "WECHAT_OPENID": "wx-openid",
        "WECHAT_TEMPLATE_ID": "wx-tpl-id",
    }
    app_config, secrets = load_config(cfg_path, env=env)

    # 1. Fetch
    def rss_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "tech.example.com":
            return httpx.Response(200, content=ai_feed_bytes)
        if request.url.host == "world.example.com":
            return httpx.Response(200, content=world_feed_bytes)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(rss_handler)) as rss_client:
        fetch_summary = await fetch_all_sources(
            app_config.sources,
            app_config.filters,
            app_config.schedule,
            client=rss_client,
            now_utc=now_utc,
        )

    assert fetch_summary.total_sources == 2
    assert fetch_summary.ok_sources == 2
    assert len(fetch_summary.articles) == 15

    # 2. Dedup
    history = load_history(app_config.history_file, now_utc=now_utc, dedup_days=7)
    dedup_result = deduplicate_articles(fetch_summary.articles, history, similarity_threshold=0.78)
    assert len(dedup_result.kept) == 15

    # 3. Curate via GeminiInteractionsDriver with mocked Interactions API client
    draft_payload = {
        "highlights": [
            "多款推理优化大模型密集发布，显著压低端侧算力成本。",
            "多国央行重申维持市场流动性稳定与跨境政策协调。",
            "产业监管与先进芯片产能扩建成为全球关注焦点。",
        ],
        "ai_tech": [
            {
                "title": f"新一代高效推理模型发布第 {i} 期进展",
                "summary": f"科技机构公布新一代推理模型进展 {i}，显存与延时同步下降。业内预计将加速企业端部署。",
                "sources": ["Mock AI Source"],
                "url": f"https://tech.example.com/ai-{i}?utm_source=rss",
            }
            for i in range(1, 9)
        ],
        "world_politics": [
            {
                "title": f"全球宏观与政策协调会议第 {i} 项共识公布",
                "summary": f"多国监管与央行代表围绕通胀与跨境结算达成第 {i} 项阶段性共识。市场预期短期波动将趋缓。",
                "sources": ["Mock World Source"],
                "url": f"https://world.example.com/policy-{i}?fbclid=abc{i}",
            }
            for i in range(1, 7)
        ],
        "tech_top_headline": "这是一个故意超过十八个字的AI科技头条标题用于验证截断",
        "world_top_headline": "全球宏观与政策协调会议达成重要阶段性共识",
    }

    captured_gemini_calls: list[dict[str, Any]] = []

    class _FakeInteractions:
        async def create(self, **kwargs: Any) -> Any:
            captured_gemini_calls.append(kwargs)
            return SimpleNamespace(
                status="completed",
                output_text=json.dumps(draft_payload, ensure_ascii=False),
            )

    fake_genai_client = SimpleNamespace(aio=SimpleNamespace(interactions=_FakeInteractions()))
    driver = GeminiInteractionsDriver(
        api_key="fake-gemini-key",
        model=app_config.ai.gemini_model,
        client=fake_genai_client,
    )

    date_str = "2026-12-28"
    report = await curate_articles(
        dedup_result.kept,
        date_str,
        app_config,
        secrets,
        primary_driver=driver,
    )
    assert len(captured_gemini_calls) == 1
    assert captured_gemini_calls[0]["model"] == "gemini-helium"
    assert captured_gemini_calls[0]["store"] is False

    total_items = len(report.ai_tech) + len(report.world_politics)
    assert 12 <= total_items <= 18
    assert 7 <= len(report.ai_tech) <= 9
    assert 6 <= len(report.world_politics) <= 9

    # Enrich 1 item with full text so Level-2 reader & 阅读全文 button are verified alongside paywall button-hiding
    report.ai_tech[0].has_full_text = True
    report.ai_tech[0].full_text_paragraphs = [
        "新一代高效推理模型在长上下文场景中大幅降低显存占用，兼顾吞吐性能与精度表现。",
        "多家云厂商与企业客户已启动集成测试，预计下季度进入规模化生产环境。",
    ]

    # 4. Render & persist HTML + history
    html_content = render_report_html(report, site_title=app_config.site_title)
    report_path = write_report_files(report, html_content, app_config.reports_dir)
    assert report_path == tmp_path / "reports" / f"{date_str}.html"
    assert report_path.is_file()

    rendered = report_path.read_text(encoding="utf-8")
    soup = BeautifulSoup(rendered, "html.parser")

    # Zero external CDN <link>, <script src=...>, or @import
    assert soup.find("link") is None
    for script in soup.find_all("script"):
        assert not script.get("src")
    for style in soup.find_all("style"):
        css_text = style.get_text()
        assert "@import" not in css_text.lower()
        assert not re.search(r"https?://", css_text, re.IGNORECASE)

    # Both sections & 12~18 cards present
    cards = soup.select("article.news-card")
    assert 12 <= len(cards) <= 18
    categories_rendered = {c.get("data-category") for c in cards}
    assert categories_rendered == {"ai_tech", "world_politics"}
    assert "30 秒今日核心导读" in rendered
    assert "阅读全文" in rendered
    assert "#article-1" in rendered
    assert "复制原文链接" in rendered

    updated_history = merge_history_with_report(
        history,
        report,
        fetch_summary.articles,
        now_utc=now_utc,
        dedup_days=7,
    )
    save_history(app_config.history_file, updated_history, now_utc=now_utc, dedup_days=7)
    assert len(load_history(app_config.history_file, now_utc=now_utc, dedup_days=7)) == total_items

    # 5. Notify via mocked WeChat API
    sent_payloads: list[dict[str, Any]] = []

    def wechat_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/cgi-bin/token":
            return httpx.Response(200, json={"access_token": "mock-token-123", "expires_in": 7200})
        if request.url.path == "/cgi-bin/message/template/send":
            body = json.loads(request.content.decode("utf-8"))
            sent_payloads.append(body)
            return httpx.Response(200, json={"errcode": 0, "errmsg": "ok", "msgid": 1001})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(wechat_handler)) as wx_client:
        wx_resp = await send_daily_report(
            report,
            f"https://demo.github.io/daily-news-push/reports/{date_str}.html",
            secrets,
            app_config.wechat,
            client=wx_client,
        )

    assert wx_resp["errcode"] == 0
    assert len(sent_payloads) == 1
    payload = sent_payloads[0]
    assert payload["touser"] == "wx-openid"
    assert payload["template_id"] == "wx-tpl-id"
    assert payload["url"] == f"https://demo.github.io/daily-news-push/reports/{date_str}.html"

    for field_name in ("date", "tech_top", "world_top", "summary"):
        val = payload["data"][field_name]["value"]
        assert isinstance(val, str) and len(val) > 0
        assert len(val) <= 18, f"Field {field_name} exceeded 18 chars: {val!r} ({len(val)})"


def test_acceptance_main_cli_dry_run_end_to_end_with_mocked_network(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Black-box CLI invocation of main(['--dry-run', ...]) verifying full wiring."""
    for var in (
        "GEMINI_API_KEY",
        "OPENAI_API_KEY",
        "WECHAT_APP_ID",
        "WECHAT_APP_SECRET",
        "WECHAT_OPENID",
        "WECHAT_TEMPLATE_ID",
        "PAGES_BASE_URL",
        "GITHUB_REPOSITORY",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "fake-key")

    now_utc = datetime.now(timezone.utc)
    recent_dt = now_utc - timedelta(hours=1)
    ai_bytes = _build_rss_feed(
        "AI",
        [
            (f"AI Item {i}", f"https://ai.example.com/{i}", f"AI summary {i}", recent_dt)
            for i in range(1, 8)
        ],
    )
    wp_bytes = _build_rss_feed(
        "World",
        [
            (f"World Item {i}", f"https://wp.example.com/{i}", f"World summary {i}", recent_dt)
            for i in range(1, 7)
        ],
    )

    history_file = tmp_path / "seen_history.json"
    initial_hist = '{"version": 1, "updated_at": null, "items": []}'
    history_file.write_text(initial_hist, encoding="utf-8")
    reports_dir = tmp_path / "reports"

    cfg = {
        "site_title": "每日早报",
        "history_file": str(history_file),
        "reports_dir": str(reports_dir),
        "ai": {"provider": "gemini", "gemini_model": "gemini-helium", "max_retries": 0},
        "sources": [
            {"name": "AI Feed", "url": "https://ai.example.com/rss", "category": "ai_tech"},
            {"name": "World Feed", "url": "https://wp.example.com/rss", "category": "world_politics"},
        ],
    }
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")

    # Patch httpx.AsyncClient used inside fetcher and genai.Client used inside curator
    from src import curator as curator_mod

    draft_json = json.dumps(
        {
            "highlights": ["导读要点一", "导读要点二", "导读要点三"],
            "ai_tech": [
                {
                    "title": f"科技快讯{i}",
                    "summary": f"科技摘要内容{i}。进一步说明行业影响。",
                    "sources": ["AI Feed"],
                    "url": f"https://ai.example.com/{i}",
                }
                for i in range(1, 8)
            ],
            "world_politics": [
                {
                    "title": f"国际要闻{i}",
                    "summary": f"时政摘要内容{i}。说明宏观政策影响。",
                    "sources": ["World Feed"],
                    "url": f"https://wp.example.com/{i}",
                }
                for i in range(1, 7)
            ],
            "tech_top_headline": "AI算力新突破",
            "world_top_headline": "多边政策协调推进",
        },
        ensure_ascii=False,
    )

    class _FakeGenAIClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.aio = SimpleNamespace(
                interactions=SimpleNamespace(create=self._create),
                aclose=self._aclose,
            )

        async def _create(self, **kwargs: Any) -> Any:
            return SimpleNamespace(status="completed", output_text=draft_json)

        async def _aclose(self) -> None:
            return None

    def rss_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "ai.example.com":
            return httpx.Response(200, content=ai_bytes)
        if request.url.host == "wp.example.com":
            return httpx.Response(200, content=wp_bytes)
        return httpx.Response(404)

    orig_async_client = httpx.AsyncClient

    def mock_async_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(rss_handler)
        return orig_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", mock_async_client)
    monkeypatch.setattr(curator_mod.genai, "Client", _FakeGenAIClient)

    rc = main_mod.main(["--dry-run", "--date", "2026-12-28", "--config", str(cfg_path)])
    assert rc == 0

    out_html = reports_dir / "2026-12-28.html"
    assert out_html.is_file()
    html_text = out_html.read_text(encoding="utf-8")
    assert "科技快讯1" in html_text
    assert "国际要闻1" in html_text
    assert history_file.read_text(encoding="utf-8") == initial_hist
