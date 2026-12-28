"""Unit tests for src/curator.py."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Literal

import httpx
import pytest
import respx
from google.genai import _interactions_errors as interactions_errors
from google.genai import errors as genai_errors

from src.config_loader import (
    AIConfig,
    AppConfig,
    ConfigError,
    FeedSource,
    FilterConfig,
    ScheduleConfig,
    SecretsConfig,
    WeChatConfig,
)
from src.curator import (
    CuratorError,
    GeminiInteractionsDriver,
    LLMCuratedDraft,
    LLMCuratedItem,
    OpenAICompatibleDriver,
    build_curator_prompts,
    curate_articles,
    finalize_curated_report,
)
from src.fetcher import RawArticle


def _make_raw(
    idx: int,
    *,
    category: Literal["ai_tech", "world_politics"] = "ai_tech",
    source_name: str = "OpenAI News",
    lang: Literal["en", "zh"] = "en",
    title: str | None = None,
    url: str | None = None,
    weight: float = 1.0,
) -> RawArticle:
    return RawArticle(
        title=title or f"Sample Headline {idx}",
        url=url or f"https://example.com/{category}/{idx}",
        source_name=source_name,
        category=category,
        lang=lang,
        published_at=datetime(2026, 12, 28, 0, idx % 60, tzinfo=timezone.utc),
        summary_text=f"Summary text for article {idx}.",
        weight=weight,
    )


def _make_app_config(
    *,
    provider: Literal["gemini", "openai_compatible"] = "gemini",
    max_retries: int = 1,
) -> AppConfig:
    return AppConfig(
        sources=[
            FeedSource(
                name="OpenAI News",
                url="https://openai.com/news/rss.xml",
                category="ai_tech",
                lang="en",
            )
        ],
        schedule=ScheduleConfig(),
        filters=FilterConfig(
            focus_keywords=["大模型", "芯片", "宏观政策"],
        ),
        ai=AIConfig(provider=provider, max_retries=max_retries),
        wechat=WeChatConfig(),
    )


def _make_sample_articles(ai_count: int = 9, wp_count: int = 9) -> list[RawArticle]:
    articles: list[RawArticle] = []
    for i in range(1, ai_count + 1):
        articles.append(
            _make_raw(
                i,
                category="ai_tech",
                source_name="TechCrunch AI" if i % 2 else "机器之心",
                lang="en" if i % 2 else "zh",
                title=f"AI Breakthrough Model {i}",
                url=f"https://tech.example.com/ai-{i}",
                weight=1.2 if i <= 3 else 1.0,
            )
        )
    for i in range(1, wp_count + 1):
        articles.append(
            _make_raw(
                100 + i,
                category="world_politics",
                source_name="BBC World" if i % 2 else "联合早报",
                lang="en" if i % 2 else "zh",
                title=f"Global Policy Update {i}",
                url=f"https://world.example.com/wp-{i}",
            )
        )
    return articles


def _make_draft_from_articles(articles: list[RawArticle]) -> LLMCuratedDraft:
    ai_items = [
        LLMCuratedItem(
            title=f"中文AI标题 {idx}",
            summary="核心事实说明。行业影响分析。",
            sources=[art.source_name],
            url=art.url,
        )
        for idx, art in enumerate([a for a in articles if a.category == "ai_tech"], start=1)
    ]
    wp_items = [
        LLMCuratedItem(
            title=f"中文时政标题 {idx}",
            summary="核心事实说明。政策影响分析。",
            sources=[art.source_name],
            url=art.url,
        )
        for idx, art in enumerate(
            [a for a in articles if a.category == "world_politics"], start=1
        )
    ]
    return LLMCuratedDraft(
        highlights=["核心导读1", "核心导读2", "核心导读3"],
        ai_tech=ai_items,
        world_politics=wp_items,
        tech_top_headline="大模型推理性能实现新突破",
        world_top_headline="央行释放最新宏观政策信号",
    )


def test_llm_schema_omits_unsupported_length_and_count_keywords() -> None:
    schema_text = json.dumps(LLMCuratedDraft.model_json_schema())
    for forbidden in ("minLength", "maxLength", "minItems", "maxItems"):
        assert forbidden not in schema_text


def test_build_curator_prompts_contains_required_instructions() -> None:
    articles = _make_sample_articles(3, 2)
    filters = FilterConfig(focus_keywords=["大模型", "半导体"])
    system_prompt, user_prompt = build_curator_prompts(articles, "2026-12-28", filters)

    assert "大模型" in system_prompt
    assert "半导体" in system_prompt
    assert "7~9" in system_prompt
    assert "6~9" in system_prompt
    assert "12~18" in system_prompt
    assert "18" in system_prompt
    assert "合并" in system_prompt
    assert "简体中文" in system_prompt
    assert "30 秒" in system_prompt
    assert "https://tech.example.com/ai-1" in user_prompt
    assert "2026-12-28" in user_prompt


@pytest.mark.asyncio
async def test_gemini_interactions_driver_calls_interactions_api_and_closes_internal_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    articles = _make_sample_articles(2, 2)
    draft = _make_draft_from_articles(articles)
    captured_kwargs: dict[str, Any] = {}
    closed_flag = {"closed": False}

    class FakeInteractions:
        async def create(self, **kwargs: Any) -> Any:
            captured_kwargs.update(kwargs)
            return SimpleNamespace(
                status="completed",
                output_text=f"```json\n{draft.model_dump_json()}\n```",
            )

    class FakeAio:
        def __init__(self) -> None:
            self.interactions = FakeInteractions()

        async def aclose(self) -> None:
            closed_flag["closed"] = True

    class FakeGenaiClient:
        def __init__(self, **kwargs: Any) -> None:
            self.init_kwargs = kwargs
            self.aio = FakeAio()

    monkeypatch.setattr("src.curator.genai.Client", FakeGenaiClient)

    driver = GeminiInteractionsDriver(api_key="gem_key", model="gemini-helium", temperature=0.2)
    parsed = await driver.generate("sys", "usr")

    assert parsed.tech_top_headline == draft.tech_top_headline
    assert closed_flag["closed"] is True
    assert captured_kwargs["model"] == "gemini-helium"
    assert captured_kwargs["system_instruction"] == "sys"
    assert captured_kwargs["input"] == "usr"
    assert captured_kwargs["generation_config"] == {"temperature": 0.2}
    assert captured_kwargs["response_format"] == {
        "type": "text",
        "mime_type": "application/json",
        "schema": LLMCuratedDraft.model_json_schema(),
    }
    assert captured_kwargs["store"] is False
    assert "response_mime_type" not in captured_kwargs


@pytest.mark.asyncio
async def test_gemini_interactions_driver_errors_and_does_not_close_injected_client() -> None:
    closed_flag = {"closed": False}

    class IncompleteInteractions:
        async def create(self, **kwargs: Any) -> Any:
            return SimpleNamespace(status="failed", output_text="")

    class InjectedClient:
        def __init__(self) -> None:
            self.aio = SimpleNamespace(
                interactions=IncompleteInteractions(),
                aclose=self._aclose,
            )

        async def _aclose(self) -> None:
            closed_flag["closed"] = True

    driver = GeminiInteractionsDriver(api_key="gem_key", client=InjectedClient())
    with pytest.raises(CuratorError, match="did not complete"):
        await driver.generate("sys", "usr")
    assert closed_flag["closed"] is False

    class EmptyTextInteractions:
        async def create(self, **kwargs: Any) -> Any:
            return SimpleNamespace(status="completed", output_text="   ")

    driver2 = GeminiInteractionsDriver(
        api_key="gem_key",
        client=SimpleNamespace(aio=SimpleNamespace(interactions=EmptyTextInteractions())),
    )
    with pytest.raises(CuratorError, match="empty"):
        await driver2.generate("sys", "usr")


@pytest.mark.asyncio
@respx.mock
async def test_openai_compatible_driver_parses_fenced_json_and_errors() -> None:
    articles = _make_sample_articles(2, 2)
    draft = _make_draft_from_articles(articles)

    route = respx.post("https://api.example.com/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": f"```json\n{draft.model_dump_json()}\n```"
                        }
                    }
                ]
            },
        )
    )

    driver = OpenAICompatibleDriver(
        api_key="oa_key",
        base_url="https://api.example.com/v1/",
        model="gpt-4o-mini",
        temperature=0.3,
    )
    parsed = await driver.generate("sys", "usr")
    assert len(parsed.ai_tech) == 2
    sent_payload = json.loads(route.calls[0].request.content.decode("utf-8"))
    assert sent_payload["response_format"] == {"type": "json_object"}
    assert sent_payload["temperature"] == 0.3

    respx.post("https://api.example.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json={"choices": [{"message": {"content": "not json"}}]})
    )
    with pytest.raises(CuratorError, match="Failed to parse"):
        await driver.generate("sys", "usr")


def test_finalize_curated_report_grounding_dedup_and_floor_preserving_trim() -> None:
    articles = _make_sample_articles(9, 9)
    # Add a specific article for fallback grounding test
    fallback_art = _make_raw(
        50,
        category="ai_tech",
        source_name="36氪",
        lang="zh",
        title="苹果发布全新M5芯片MacBook Pro",
        url="https://36kr.com/p/50",
    )
    articles.append(fallback_art)

    draft = _make_draft_from_articles(articles[:18])
    # Tracking params on first URL should normalize and match canonical raw URL
    draft.ai_tech[0].url = f"{articles[0].url}?utm_source=rss&fbclid=xyz"
    draft.ai_tech[0].sources = ["TechCrunch AI", "TechCrunch AI", "OpenAI News", " "]
    # Duplicate of item 0 placed in world_politics should be removed
    draft.world_politics.insert(
        0,
        LLMCuratedItem(
            title="重复条目",
            summary="重复内容。",
            sources=["TechCrunch AI"],
            url=articles[0].url,
        ),
    )
    # Fabricated URL should be dropped
    draft.ai_tech.append(
        LLMCuratedItem(
            title="完全编造的假新闻",
            summary="假摘要。",
            sources=["FakeSource"],
            url="https://fake.example.com/hallucinated",
        )
    )
    # Fallback grounding via source_name + title_similarity >= 0.70
    draft.ai_tech.append(
        LLMCuratedItem(
            title="苹果发布全新M5芯片MacBook Pro",
            summary="苹果正式发布新芯片。",
            sources=["36氪"],
            url="https://36kr.com/wrong-redirect-url",
        )
    )
    draft.tech_top_headline = "这是一条非常非常长且必定超过十八个字符限制的科技头条标题"
    draft.world_top_headline = "这是一条非常非常长且必定超过十八个字符限制的时政头条标题"

    filters = FilterConfig(
        ai_tech_min=7,
        ai_tech_max=9,
        world_politics_min=6,
        world_politics_max=9,
        total_min=12,
        total_max=15,
    )
    report = finalize_curated_report(draft, articles, "2026-12-28", filters)

    # ai_tech had 9 + 1 fallback = 10 -> capped at ai_tech_max=9
    # world_politics had 9 (dup removed) -> 9
    # Total 18 > total_max=15:
    # Step 1: wp excess = 9-6=3 > ai excess = 9-7=2 -> pop wp (9->8)
    # Step 2: wp excess = 8-6=2 == ai excess = 9-7=2, len(ai)=9 > len(wp)=8 -> pop ai (9->8)
    # Step 3: wp excess = 8-6=2 > ai excess = 8-7=1 -> pop wp (8->7)
    # Final counts: ai_tech=8, world_politics=7, total=15
    assert len(report.ai_tech) == 8
    assert len(report.world_politics) == 7
    assert report.ai_tech[0].url == articles[0].url
    assert report.ai_tech[0].sources == ["TechCrunch AI", "OpenAI News"]
    assert all("hallucinated" not in item.url for item in report.ai_tech)
    assert len(report.card.date) <= 18
    assert len(report.card.tech_top) <= 18
    assert len(report.card.world_top) <= 18
    assert len(report.card.summary) <= 18
    assert 3 <= report.reading_minutes <= 5


def test_finalize_curated_report_raises_when_all_items_ungrounded() -> None:
    articles = _make_sample_articles(2, 2)
    draft = LLMCuratedDraft(
        highlights=["导读"],
        ai_tech=[
            LLMCuratedItem(
                title="Fabricated",
                summary="Fake",
                sources=["Unknown"],
                url="https://hallucinated.example.com/1",
            )
        ],
        world_politics=[],
        tech_top_headline="头条",
        world_top_headline="要闻",
    )
    with pytest.raises(CuratorError, match="No valid grounded items"):
        finalize_curated_report(draft, articles, "2026-12-28", FilterConfig())


@pytest.mark.asyncio
async def test_curate_articles_missing_key_fails_fast() -> None:
    articles = _make_sample_articles(2, 2)
    cfg = _make_app_config(provider="gemini", max_retries=2)
    with pytest.raises(ConfigError, match="GEMINI_API_KEY"):
        await curate_articles(articles, "2026-12-28", cfg, SecretsConfig())


@pytest.mark.asyncio
async def test_curate_articles_retries_on_api_error_and_falls_back_to_openai(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", _no_sleep)

    articles = _make_sample_articles(2, 2)
    draft = _make_draft_from_articles(articles)
    cfg = _make_app_config(provider="gemini", max_retries=1)
    secrets = SecretsConfig(gemini_api_key="g_key", openai_api_key="o_key")

    # Case 1: primary fails once with APIError then succeeds on retry
    calls = {"primary": 0}

    class RetrySuccessPrimary:
        async def generate(self, sys_p: str, usr_p: str) -> LLMCuratedDraft:
            calls["primary"] += 1
            if calls["primary"] == 1:
                raise genai_errors.APIError(503, {"error": {"message": "overloaded"}})
            return draft

    report = await curate_articles(
        articles,
        "2026-12-28",
        cfg,
        secrets,
        primary_driver=RetrySuccessPrimary(),
    )
    assert calls["primary"] == 2
    assert len(report.ai_tech) == 2

    # Case 2: primary exhausts retries with httpx.HTTPError, fallback succeeds
    class AlwaysFailPrimary:
        async def generate(self, sys_p: str, usr_p: str) -> LLMCuratedDraft:
            raise httpx.ConnectTimeout("timeout")

    fallback_calls = {"count": 0}

    class SuccessFallback:
        async def generate(self, sys_p: str, usr_p: str) -> LLMCuratedDraft:
            fallback_calls["count"] += 1
            return draft

    report2 = await curate_articles(
        articles,
        "2026-12-28",
        cfg,
        secrets,
        primary_driver=AlwaysFailPrimary(),
        fallback_driver=SuccessFallback(),
    )
    assert fallback_calls["count"] == 1
    assert len(report2.world_politics) == 2

    # Case 3: primary fails and no fallback key/driver -> CuratorError
    with pytest.raises(CuratorError):
        await curate_articles(
            articles,
            "2026-12-28",
            cfg,
            SecretsConfig(gemini_api_key="g_key"),
            primary_driver=AlwaysFailPrimary(),
        )


@pytest.mark.asyncio
@respx.mock
async def test_curate_articles_with_gemini_driver_retries_and_falls_back_on_interactions_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", _no_sleep)

    articles = _make_sample_articles(2, 2)
    draft = _make_draft_from_articles(articles)
    cfg = _make_app_config(provider="gemini", max_retries=2)
    secrets = SecretsConfig(
        gemini_api_key="g_key",
        openai_api_key="o_key",
        openai_base_url="https://api.example.com/v1",
        openai_model="gpt-4o-mini",
    )

    req = httpx.Request("POST", "https://generativelanguage.googleapis.com/v1beta/interactions")
    resp = httpx.Response(500, request=req)
    interactions_calls = {"count": 0}

    class FailingInteractions:
        async def create(self, **kwargs: Any) -> Any:
            interactions_calls["count"] += 1
            if interactions_calls["count"] == 1:
                raise interactions_errors.APITimeoutError(request=req)
            raise interactions_errors.InternalServerError(
                "transient internal error",
                response=resp,
                body={"error": {"message": "internal"}},
            )

    fake_client = SimpleNamespace(aio=SimpleNamespace(interactions=FailingInteractions()))
    gemini_driver = GeminiInteractionsDriver(
        api_key="g_key",
        model="gemini-helium",
        client=fake_client,
    )

    openai_route = respx.post("https://api.example.com/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={"choices": [{"message": {"content": draft.model_dump_json()}}]},
        )
    )

    report = await curate_articles(
        articles,
        "2026-12-28",
        cfg,
        secrets,
        primary_driver=gemini_driver,
    )

    assert interactions_calls["count"] == 3  # 1 initial + max_retries=2
    assert openai_route.call_count == 1
    assert len(report.ai_tech) == 2
    assert len(report.world_politics) == 2
