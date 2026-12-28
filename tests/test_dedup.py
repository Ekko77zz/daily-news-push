"""Unit tests for src/dedup.py."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from src.dedup import (
    HistoryEntry,
    deduplicate_articles,
    load_history,
    merge_history_with_report,
    normalize_title,
    normalize_url,
    save_history,
    title_similarity,
)


@dataclass
class _StubArticle:
    title: str
    url: str
    source_name: str
    category: Literal["ai_tech", "world_politics"] = "ai_tech"
    lang: Literal["en", "zh"] = "en"
    published_at: datetime = field(default_factory=lambda: datetime(2026, 12, 28, tzinfo=timezone.utc))
    summary_text: str = ""
    weight: float = 1.0


@dataclass
class _StubCuratedItem:
    title: str
    summary: str
    category: Literal["ai_tech", "world_politics"]
    sources: list[str]
    url: str


@dataclass
class _StubReport:
    ai_tech: list[_StubCuratedItem] = field(default_factory=list)
    world_politics: list[_StubCuratedItem] = field(default_factory=list)


def test_normalize_url_strips_tracking_www_ports_fragments_and_trailing_slash() -> None:
    u1 = "HTTPS://WWW.Example.com:443/news/ai/?utm_source=x&b=2&fbclid=abc&a=1#top"
    u2 = "https://example.com/news/ai?a=1&b=2&utm_medium=rss"
    assert normalize_url(u1) == "https://example.com/news/ai?a=1&b=2"
    assert normalize_url(u1) == normalize_url(u2)

    assert normalize_url("http://www.foo.org:80/") == "http://foo.org"
    assert normalize_url("https://foo.org:8443/path/") == "https://foo.org:8443/path"


def test_normalize_title_and_similarity_cjk_and_english() -> None:
    assert normalize_title("OpenAI发布新一代推理模型 - 36氪") == "openai发布新一代推理模型"
    assert normalize_title("Anthropic launches Claude update | TechCrunch") == "anthropic launches claude update"

    sim_zh = title_similarity(
        "微软发布新一代AI芯片：性能翻倍 - 36氪",
        "微软正式发布新一代AI芯片，性能提升一倍",
    )
    assert sim_zh >= 0.7

    sim_en = title_similarity(
        "OpenAI launches new reasoning model for developers | The Verge",
        "OpenAI launches new reasoning model for developers",
    )
    assert sim_en == 1.0

    assert title_similarity("", "OpenAI launches model") == 0.0
    assert title_similarity("苹果发布新MacBook", "美联储维持基准利率不变") < 0.3


def test_load_and_save_history_prunes_and_handles_corrupt_files(tmp_path: Path) -> None:
    now = datetime(2026, 12, 28, 0, 40, tzinfo=timezone.utc)
    hist_path = tmp_path / "data" / "seen_history.json"

    # Missing file -> empty list
    assert load_history(hist_path, now_utc=now, dedup_days=7) == []

    # Corrupt JSON -> fail-safe empty list
    hist_path.parent.mkdir(parents=True, exist_ok=True)
    hist_path.write_text("{corrupt json", encoding="utf-8")
    assert load_history(hist_path, now_utc=now, dedup_days=7) == []

    # Save mixed fresh and expired entries
    fresh = HistoryEntry(
        url="https://www.example.com/fresh?utm_source=rss",
        title="Fresh News",
        norm_title="fresh news",
        seen_at=now - timedelta(days=2),
        category="ai_tech",
    )
    expired = HistoryEntry(
        url="https://example.com/old",
        title="Old News",
        norm_title="old news",
        seen_at=now - timedelta(days=9),
        category="world_politics",
    )
    save_history(hist_path, [fresh, expired], now_utc=now, dedup_days=7)

    loaded = load_history(hist_path, now_utc=now, dedup_days=7)
    assert len(loaded) == 1
    assert loaded[0].url == "https://example.com/fresh"
    assert loaded[0].title == "Fresh News"


def test_deduplicate_articles_empty_history_and_batch_url_only() -> None:
    # Two different sources reporting the same event MUST both remain in batch
    a1 = _StubArticle(
        title="OpenAI launches GPT-Next",
        url="https://techcrunch.com/openai-gpt-next?utm_source=tc",
        source_name="TechCrunch",
        weight=1.2,
    )
    a2 = _StubArticle(
        title="OpenAI launches GPT-Next today",
        url="https://theverge.com/openai-gpt-next",
        source_name="The Verge",
        weight=1.0,
    )
    # Exact URL duplicate (after normalization) in batch, higher weight should win
    a3 = _StubArticle(
        title="OpenAI launches GPT-Next",
        url="https://www.techcrunch.com/openai-gpt-next/?fbclid=999",
        source_name="TechCrunch Mirror",
        weight=2.0,
    )

    res = deduplicate_articles([a1, a2, a3], history=[], similarity_threshold=0.78)
    assert len(res.kept) == 2
    assert res.dropped_batch_url == 1
    assert res.dropped_history_url == 0
    assert res.dropped_history_title == 0
    assert res.kept[0].source_name == "TechCrunch Mirror"
    assert res.kept[1].source_name == "The Verge"


def test_deduplicate_articles_filters_history_url_and_title() -> None:
    now = datetime(2026, 12, 28, tzinfo=timezone.utc)
    history = [
        HistoryEntry(
            url="https://example.com/seen-url",
            title="Completely different title",
            norm_title="completely different title",
            seen_at=now - timedelta(days=1),
            category="ai_tech",
        ),
        HistoryEntry(
            url="https://other.com/abc",
            title="英伟达发布新一代Rubin架构AI芯片",
            norm_title="英伟达发布新一代rubin架构ai芯片",
            seen_at=now - timedelta(days=1),
            category="ai_tech",
        ),
    ]

    by_url = _StubArticle(
        title="Brand New Headline",
        url="https://www.example.com/seen-url/?utm_campaign=feed",
        source_name="S1",
    )
    by_title = _StubArticle(
        title="英伟达正式发布新一代Rubin架构AI芯片 - 机器之心",
        url="https://jiqizhixin.com/rubin-chip",
        source_name="机器之心",
    )
    fresh = _StubArticle(
        title="Fed holds interest rates steady amid inflation watch",
        url="https://bbc.co.uk/news/fed-rates",
        source_name="BBC World",
        category="world_politics",
    )

    res = deduplicate_articles([by_url, by_title, fresh], history=history, similarity_threshold=0.78)
    assert len(res.kept) == 1
    assert res.kept[0].title == fresh.title
    assert res.dropped_history_url == 1
    assert res.dropped_history_title == 1


def test_merge_history_with_report_records_primary_and_secondary_sources() -> None:
    now = datetime(2026, 12, 28, 1, 0, tzinfo=timezone.utc)
    old_valid = HistoryEntry(
        url="https://example.com/yesterday",
        title="Yesterday Story",
        norm_title="yesterday story",
        seen_at=now - timedelta(days=1),
        category="world_politics",
    )
    old_expired = HistoryEntry(
        url="https://example.com/ancient",
        title="Ancient Story",
        norm_title="ancient story",
        seen_at=now - timedelta(days=10),
        category="world_politics",
    )

    raw1 = _StubArticle(
        title="美联储维持基准利率不变",
        url="https://reuters.com/fed-rates?utm_source=rss",
        source_name="Reuters",
        category="world_politics",
    )
    raw2 = _StubArticle(
        title="美联储宣布维持基准利率不变",
        url="https://bbc.co.uk/fed-rates",
        source_name="BBC World",
        category="world_politics",
    )
    unrelated_raw = _StubArticle(
        title="某厂商发布新款蓝牙耳机",
        url="https://ithome.com/earbuds",
        source_name="IT之家",
        category="ai_tech",
    )

    report = _StubReport(
        world_politics=[
            _StubCuratedItem(
                title="美联储维持基准利率不变",
                summary="美联储决定维持当前利率不变，市场关注后续通胀数据。",
                category="world_politics",
                sources=["Reuters", "BBC World"],
                url="https://reuters.com/fed-rates",
            )
        ]
    )

    merged = merge_history_with_report(
        [old_valid, old_expired],
        report,
        [raw1, raw2, unrelated_raw],
        now_utc=now,
        dedup_days=7,
    )

    urls = {entry.url for entry in merged}
    assert "https://example.com/yesterday" in urls
    assert "https://example.com/ancient" not in urls
    assert "https://reuters.com/fed-rates" in urls
    assert "https://bbc.co.uk/fed-rates" in urls
    assert "https://ithome.com/earbuds" not in urls

    by_url = {entry.url: entry for entry in merged}
    assert by_url["https://reuters.com/fed-rates"].title == "美联储维持基准利率不变"
    assert by_url["https://bbc.co.uk/fed-rates"].title == "美联储宣布维持基准利率不变"
