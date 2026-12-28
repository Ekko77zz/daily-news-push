from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
import respx

from src.config_loader import FeedSource, FilterConfig, ScheduleConfig
from src.fetcher import (
    FetchError,
    extract_entry_summary,
    fetch_all_sources,
    is_blocked,
    parse_entry_datetime,
    parse_feed_bytes,
    strip_html,
)


def _make_source(
    name: str = "TestFeed",
    url: str = "https://example.com/rss.xml",
    category: str = "ai_tech",
    lang: str = "en",
    weight: float = 1.0,
    enabled: bool = True,
    timeout_seconds: float | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        name=name,
        url=url,
        category=category,
        lang=lang,
        weight=weight,
        enabled=enabled,
        timeout_seconds=timeout_seconds,
    )


def _make_filters(
    blocked_keywords: list[str] | None = None,
    max_items_per_source: int = 15,
) -> SimpleNamespace:
    return SimpleNamespace(
        blocked_keywords=blocked_keywords or [],
        max_items_per_source=max_items_per_source,
    )


def _make_schedule(lookback_hours: int = 36) -> SimpleNamespace:
    return SimpleNamespace(lookback_hours=lookback_hours)


def test_strip_html_removes_scripts_styles_and_truncates() -> None:
    raw = (
        "<div><script>alert('xss');</script><style>.a{color:red}</style>"
        "<noscript>enable js</noscript><p>Hello &amp; <b>World!</b></p>"
        "<p>  New   Line.</p></div>"
    )
    assert strip_html(raw) == "Hello & World! New Line."

    long_html = "<p>" + ("word " * 200) + "</p>"
    cleaned = strip_html(long_html)
    assert len(cleaned) <= 600
    assert cleaned.endswith("…")


def test_extract_entry_summary_atom_content_fallback() -> None:
    entry_with_summary = {
        "summary": "<p>Primary summary</p>",
        "description": "<p>Fallback desc</p>",
        "content": [{"value": "<p>Atom body</p>"}],
    }
    assert extract_entry_summary(entry_with_summary) == "Primary summary"

    entry_with_desc = {
        "summary": "   ",
        "description": "<p>Description text</p>",
        "content": [{"value": "<p>Atom body</p>"}],
    }
    assert extract_entry_summary(entry_with_desc) == "Description text"

    entry_atom_only = {
        "summary": "",
        "content": [{"value": "<script>bad()</script><p>Atom <b>content</b> fallback</p>"}],
    }
    assert extract_entry_summary(entry_atom_only) == "Atom content fallback"


def test_parse_entry_datetime_variants() -> None:
    dt_rfc = parse_entry_datetime({"published": "Mon, 28 Dec 2026 08:30:00 +0800"})
    assert dt_rfc == datetime(2026, 12, 28, 0, 30, tzinfo=timezone.utc)

    dt_iso_z = parse_entry_datetime({"updated": "2026-12-28T01:15:00Z"})
    assert dt_iso_z == datetime(2026, 12, 28, 1, 15, tzinfo=timezone.utc)

    dt_naive = parse_entry_datetime({"published": "2026-12-28 05:00:00"})
    assert dt_naive == datetime(2026, 12, 28, 5, 0, tzinfo=timezone.utc)
    assert dt_naive.tzinfo == timezone.utc

    dt_struct = parse_entry_datetime(
        {"published_parsed": (2026, 12, 28, 2, 0, 0, 0, 362, 0)}
    )
    assert dt_struct == datetime(2026, 12, 28, 2, 0, tzinfo=timezone.utc)

    assert parse_entry_datetime({"published": "not-a-date"}) is None
    assert parse_entry_datetime({}) is None


def test_is_blocked_case_insensitive() -> None:
    assert is_blocked("Mega Coupon Deal on Phone", ["promo", "coupon"]) is True
    assert is_blocked("OpenAI releases new model", ["", "  ", "celebrity"]) is False


def test_parse_feed_bytes_filters_dates_links_keywords_and_undated_cap() -> None:
    now = datetime(2026, 12, 28, 1, 0, tzinfo=timezone.utc)
    fresh_date = (now - timedelta(hours=2)).strftime("%a, %d %b %Y %H:%M:%S GMT")
    old_date = (now - timedelta(hours=40)).strftime("%a, %d %b %Y %H:%M:%S GMT")

    rss_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0">
      <channel>
        <title>Sample</title>
        <item>
          <title>Fresh AI Chip Breakthrough</title>
          <link>https://example.com/fresh-1</link>
          <pubDate>{fresh_date}</pubDate>
          <description><![CDATA[<p>New GPU architecture unveiled.</p>]]></description>
        </item>
        <item>
          <title>Old News Story</title>
          <link>https://example.com/old</link>
          <pubDate>{old_date}</pubDate>
          <description>Too old to keep</description>
        </item>
        <item>
          <title>Blocked Promo Coupon</title>
          <link>https://example.com/blocked</link>
          <pubDate>{fresh_date}</pubDate>
          <description>Huge discount today</description>
        </item>
        <item>
          <title>Bad Link Entry</title>
          <link>javascript:alert(1)</link>
          <pubDate>{fresh_date}</pubDate>
          <description>Should be dropped</description>
        </item>
        <item><title>Undated 1</title><link>https://example.com/u1</link></item>
        <item><title>Undated 2</title><link>https://example.com/u2</link></item>
        <item><title>Undated 3</title><link>https://example.com/u3</link></item>
        <item><title>Undated 4</title><link>https://example.com/u4</link></item>
        <item><title>Undated 5</title><link>https://example.com/u5</link></item>
        <item><title>Undated 6</title><link>https://example.com/u6</link></item>
      </channel>
    </rss>
    """.encode("utf-8")

    articles, total_raw = parse_feed_bytes(
        rss_xml,
        _make_source(),
        now_utc=now,
        lookback_hours=36,
        blocked_keywords=["COUPON"],
        max_items=10,
    )
    assert total_raw == 10
    urls = [a.url for a in articles]
    assert "https://example.com/fresh-1" in urls
    assert "https://example.com/old" not in urls
    assert "https://example.com/blocked" not in urls
    assert "javascript:alert(1)" not in urls
    assert "https://example.com/u5" in urls
    assert "https://example.com/u6" not in urls
    assert len(articles) == 6


def test_parse_feed_bytes_bozo_handling() -> None:
    now = datetime(2026, 12, 28, 1, 0, tzinfo=timezone.utc)
    source = _make_source()

    with pytest.raises(ValueError, match="Malformed feed"):
        parse_feed_bytes(
            b"<<<not valid xml at all>>>",
            source,
            now_utc=now,
            lookback_hours=36,
            blocked_keywords=[],
            max_items=10,
        )

    # Bozo with recoverable entries (e.g. unescaped ampersand in XML) should still parse
    recoverable_atom = b"""<?xml version="1.0" encoding="utf-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <title>Test & Stuff</title>
      <entry>
        <title>Valid Atom Entry</title>
        <link href="https://example.com/atom-1"/>
        <updated>2026-12-28T00:00:00Z</updated>
        <content type="html">&lt;p&gt;Atom full body&lt;/p&gt;</content>
      </entry>
    </feed>
    """
    articles, total_raw = parse_feed_bytes(
        recoverable_atom,
        source,
        now_utc=now,
        lookback_hours=36,
        blocked_keywords=[],
        max_items=10,
    )
    assert total_raw == 1
    assert len(articles) == 1
    assert articles[0].summary_text == "Atom full body"


@pytest.mark.asyncio
async def test_fetch_all_sources_isolates_failures_and_respects_concurrency() -> None:
    now = datetime(2026, 12, 28, 1, 0, tzinfo=timezone.utc)
    fresh_date = (now - timedelta(hours=1)).strftime("%a, %d %b %Y %H:%M:%S GMT")
    old_date = (now - timedelta(hours=60)).strftime("%a, %d %b %Y %H:%M:%S GMT")

    rss_ok = f"""<?xml version="1.0"?>
    <rss version="2.0"><channel><title>OK</title>
      <item><title>AI Model Launch</title><link>https://ok.example.com/1</link><pubDate>{fresh_date}</pubDate></item>
    </channel></rss>""".encode("utf-8")

    rss_empty = f"""<?xml version="1.0"?>
    <rss version="2.0"><channel><title>OldOnly</title>
      <item><title>Stale Item</title><link>https://empty.example.com/1</link><pubDate>{old_date}</pubDate></item>
    </channel></rss>""".encode("utf-8")

    in_flight = 0
    max_seen = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal in_flight, max_seen
        in_flight += 1
        max_seen = max(max_seen, in_flight)
        try:
            await asyncio.sleep(0.01)
            url = str(request.url)
            if "ok1" in url or "ok2" in url:
                return httpx.Response(200, content=rss_ok)
            if "empty" in url:
                return httpx.Response(200, content=rss_empty)
            if "err500" in url:
                return httpx.Response(500, text="Server Error")
            if "timeout" in url:
                raise httpx.ReadTimeout("timed out", request=request)
            return httpx.Response(404)
        finally:
            in_flight -= 1

    sources = [
        _make_source(name="OK1", url="https://ok1.example.com/rss"),
        _make_source(name="OK2", url="https://ok2.example.com/rss", category="world_politics"),
        _make_source(name="EmptyFeed", url="https://empty.example.com/rss"),
        _make_source(name="Server500", url="https://err500.example.com/rss"),
        _make_source(name="TimeoutFeed", url="https://timeout.example.com/rss", timeout_seconds=1.0),
        _make_source(name="DisabledFeed", url="https://disabled.example.com/rss", enabled=False),
    ]

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        summary = await fetch_all_sources(
            sources,
            _make_filters(),
            _make_schedule(36),
            client=client,
            now_utc=now,
            max_concurrency=2,
        )

    assert max_seen <= 2
    assert summary.total_sources == 5
    assert summary.ok_sources == 2
    assert summary.empty_sources == 1
    assert summary.failed_sources == 2
    assert len(summary.articles) == 2
    status_by_name = {r.source_name: r.status for r in summary.source_results}
    assert status_by_name == {
        "OK1": "ok",
        "OK2": "ok",
        "EmptyFeed": "empty",
        "Server500": "error",
        "TimeoutFeed": "error",
    }


@pytest.mark.asyncio
async def test_fetch_all_sources_raises_fetch_error_when_zero_articles() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="Unavailable")

    sources = [_make_source(name="FailOnly", url="https://fail.example.com/rss")]
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(FetchError):
            await fetch_all_sources(
                sources,
                _make_filters(),
                _make_schedule(36),
                client=client,
            )


@pytest.mark.asyncio
async def test_fetch_all_sources_with_internal_client_and_config_models() -> None:
    now = datetime(2026, 12, 28, 1, 0, tzinfo=timezone.utc)
    fresh_date = (now - timedelta(hours=1)).strftime("%a, %d %b %Y %H:%M:%S GMT")
    rss_body = f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>Tech</title>
      <item>
        <title>OpenAI 发布新推理模型</title>
        <link>https://tech.example.com/post-1</link>
        <pubDate>{fresh_date}</pubDate>
        <description>支持多模态上下文理解。</description>
      </item>
    </channel></rss>""".encode("utf-8")

    sources = [
        FeedSource(
            name="TechFeed",
            url="https://tech.example.com/rss.xml",
            category="ai_tech",
            lang="zh",
            weight=1.5,
        )
    ]
    filters = FilterConfig()
    schedule = ScheduleConfig()

    with respx.mock(assert_all_called=True) as mock_router:
        mock_router.get("https://tech.example.com/rss.xml").mock(
            return_value=httpx.Response(200, content=rss_body)
        )
        summary = await fetch_all_sources(sources, filters, schedule, now_utc=now)

    assert summary.total_sources == 1
    assert summary.ok_sources == 1
    assert len(summary.articles) == 1
    assert summary.articles[0].title == "OpenAI 发布新推理模型"
    assert summary.articles[0].weight == 1.5
