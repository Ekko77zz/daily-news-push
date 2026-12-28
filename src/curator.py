"""AI-powered news curation, cross-source merging, grounding, and post-processing."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal, Optional, Sequence
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx
from google import genai
from google.genai import errors as genai_errors
from pydantic import BaseModel, Field, ValidationError, field_validator

from src.config_loader import AppConfig, FilterConfig, SecretsConfig, validate_runtime_secrets
from src.dedup import normalize_url, title_similarity
from src.notifier import truncate_wechat_field

if TYPE_CHECKING:
    from src.fetcher import RawArticle

logger = logging.getLogger(__name__)

_WEEKDAYS_ZH = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
_JSON_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL | re.IGNORECASE)
_FALLBACK_GROUNDING_SIMILARITY = 0.70


class CuratorError(RuntimeError):
    """Raised when AI curation or post-processing fails."""


class CuratedItem(BaseModel):
    """Finalized, grounded news item ready for rendering and history persistence."""

    title: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    category: Literal["ai_tech", "world_politics"]
    sources: list[str] = Field(min_length=1)
    url: str
    resolved_url: Optional[str] = None
    published_at: Optional[str] = None
    has_full_text: bool = False
    full_text_paragraphs: list[str] = Field(default_factory=list)
    original_en_paragraphs: list[str] = Field(default_factory=list)
    is_translated_full_text: bool = False

    @field_validator("url")
    @classmethod
    def _validate_http_url(cls, value: str) -> str:
        cleaned = value.strip()
        parsed = urlsplit(cleaned)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            raise ValueError("CuratedItem.url must be a valid http:// or https:// URL")
        return cleaned


class WeChatCardFields(BaseModel):
    """WeChat template card fields, each strictly bounded in character count."""

    date: str
    tech_top: str
    world_top: str
    summary: str


class CuratedReport(BaseModel):
    """Complete curated daily briefing report."""

    date_str: str
    highlights: list[str] = Field(min_length=1)
    ai_tech: list[CuratedItem]
    world_politics: list[CuratedItem]
    card: WeChatCardFields
    reading_minutes: int = Field(default=4, ge=1, le=15)
    generated_at: str

    @field_validator("date_str")
    @classmethod
    def _validate_date_str(cls, value: str) -> str:
        cleaned = value.strip()
        datetime.strptime(cleaned, "%Y-%m-%d")
        return cleaned


class LLMCuratedItem(BaseModel):
    """Schema passed to LLM structured output for an individual curated news item."""

    title: str = Field(description="Concise Simplified Chinese news headline")
    summary: str = Field(
        description="2-3 sentences in Simplified Chinese covering core facts and impact"
    )
    sources: list[str] = Field(
        description="Media source names reporting this event; include all merged sources"
    )
    url: str = Field(description="Exact primary article URL copied from the provided candidate list")


class LLMCuratedDraft(BaseModel):
    """Schema passed to LLM structured output for the daily report draft."""

    highlights: list[str] = Field(
        description="3-5 crisp core takeaways for the 30-second morning briefing"
    )
    ai_tech: list[LLMCuratedItem] = Field(description="Curated AI & Tech items")
    world_politics: list[LLMCuratedItem] = Field(description="Curated World & Politics items")
    tech_top_headline: str = Field(
        description="Top AI/Tech headline strictly <= 18 Chinese characters"
    )
    world_top_headline: str = Field(
        description="Top World/Politics headline strictly <= 18 Chinese characters"
    )


def _strip_json_fences(raw_text: str) -> str:
    text = raw_text.strip()
    match = _JSON_FENCE_RE.match(text)
    if match:
        return match.group(1).strip()
    return text


def _parse_llm_draft(raw_text: str | None) -> LLMCuratedDraft:
    if not raw_text or not raw_text.strip():
        raise CuratorError("LLM returned empty response text")
    cleaned = _strip_json_fences(raw_text)
    try:
        return LLMCuratedDraft.model_validate_json(cleaned)
    except (ValidationError, json.JSONDecodeError, ValueError) as exc:
        raise CuratorError(f"Failed to parse LLM output into LLMCuratedDraft: {exc}") from exc


def build_curator_prompts(
    articles: Sequence[RawArticle],
    date_str: str,
    filters: FilterConfig,
) -> tuple[str, str]:
    """Build system and user prompts for daily Chinese news compilation."""
    focus_text = (
        "、".join(kw.strip() for kw in filters.focus_keywords if kw.strip())
        if filters.focus_keywords
        else "大模型、AI应用、芯片硬件、国际地缘与宏观政策"
    )

    system_prompt = (
        f"你是一名服务于专业读者的资深中文科技与国际时政早报主编，正在编写 {date_str} 的《每日早报》。\n"
        "请从用户提供的候选新闻列表中筛选、合并并编译为高质量的简体中文晨读早报。\n\n"
        "【核心筛选与边界要求】\n"
        f"1. 重点关注领域与关键词：{focus_text}。优先保留高影响力事件及高权重媒体报道。\n"
        "2. 严格条数控制：\n"
        f"   - ai_tech（AI 与科技互联网）：{filters.ai_tech_min}~{filters.ai_tech_max} 条，聚焦大模型、AI 应用、芯片硬件与科技巨头动向；坚决剔除手机/数码促销优惠、凑单水文、单纯评测跑分。\n"
        f"   - world_politics（国内外时政与社会热点）：{filters.world_politics_min}~{filters.world_politics_max} 条，聚焦国际地缘、宏观经济政策与重大公共事件；坚决剔除娱乐八卦、体育赛事比分与琐碎地方社会新闻。\n"
        f"   - 全篇总条数控制在 {filters.total_min}~{filters.total_max} 条（3~5 分钟晨读体量）。\n"
        "3. 跨源同事件合并：若多家媒体报道同一事件，请合并为 1 条，并在 `sources` 数组中列出所有报道该事件的媒体名称（保留原始媒体名）。\n"
        "4. 英文资讯中文编译：将所有英文或中英混杂报道统一编译为自然流畅、专业克制的简体中文：\n"
        "   - `title`：简洁有力的中文新闻标题（避免标题党）。\n"
        "   - `summary`：2~3 句中文摘要，清晰交代「核心事实 + 行业/政策影响或意义」。\n"
        "5. 顶部 30 秒核心导读（`highlights`）：提炼 3~5 条今日最核心的趋势或要点，每条一句话。\n"
        "6. 微信卡片头条（`tech_top_headline`、`world_top_headline`）：各自提炼对应板块最重要的一条头条标题，必须严格不超过 18 个字符（含标点与空格）。\n"
        "7. URL 真实性铁律：每条入选新闻的 `url` 必须逐字原样复制自下方候选新闻列表中的某一条链接，严禁编造、改写或猜测任何 URL。\n"
        "8. 严格按照 JSON 对象输出，必须包含键：highlights、ai_tech、world_politics、tech_top_headline、world_top_headline。"
    )

    ordered = sorted(
        articles,
        key=lambda a: (float(a.weight), a.published_at.timestamp()),
        reverse=True,
    )
    compact_candidates = [
        {
            "index": idx,
            "category": article.category,
            "source": article.source_name,
            "lang": article.lang,
            "weight": article.weight,
            "published_at": article.published_at.isoformat(),
            "title": article.title,
            "url": article.url,
            "summary": article.summary_text,
        }
        for idx, article in enumerate(ordered, start=1)
    ]

    user_prompt = (
        f"日期：{date_str}\n"
        f"候选新闻总数：{len(compact_candidates)}\n"
        "请严格基于以下候选新闻列表完成筛选、合并与中文编译，并仅输出符合要求的 JSON：\n"
        f"{json.dumps(compact_candidates, ensure_ascii=False, indent=2)}"
    )
    return system_prompt, user_prompt


class GeminiInteractionsDriver:
    """Primary AI curation driver powered by google-genai Interactions API."""

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-helium",
        temperature: float = 0.2,
        timeout_seconds: float = 90.0,
        client: Any | None = None,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.temperature = temperature
        self.timeout_seconds = timeout_seconds
        self._client = client

    async def generate(self, system_prompt: str, user_prompt: str) -> LLMCuratedDraft:
        owns_client = self._client is None
        client = (
            self._client
            if self._client is not None
            else genai.Client(
                api_key=self.api_key,
                http_options={"timeout": int(self.timeout_seconds * 1000)},
            )
        )
        try:
            interaction = await client.aio.interactions.create(
                model=self.model,
                system_instruction=system_prompt,
                input=user_prompt,
                generation_config={"temperature": self.temperature},
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": LLMCuratedDraft.model_json_schema(),
                },
                store=False,
            )
        except asyncio.CancelledError:
            raise
        except CuratorError:
            raise
        except Exception as exc:
            raise CuratorError(f"Gemini Interactions API error: {exc}") from exc
        finally:
            if owns_client and hasattr(client, "aio") and hasattr(client.aio, "aclose"):
                await client.aio.aclose()

        status = getattr(interaction, "status", None)
        if status != "completed":
            raise CuratorError(
                f"Gemini interaction did not complete (status={status!r})"
            )

        output_text = getattr(interaction, "output_text", None)
        return _parse_llm_draft(output_text)


class OpenAICompatibleDriver:
    """Fallback AI curation driver targeting OpenAI-compatible /chat/completions APIs."""

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        temperature: float = 0.2,
        timeout_seconds: float = 90.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.temperature = temperature
        self.timeout_seconds = timeout_seconds
        self._client = client

    async def generate(self, system_prompt: str, user_prompt: str) -> LLMCuratedDraft:
        schema_json = json.dumps(LLMCuratedDraft.model_json_schema(), ensure_ascii=False)
        enriched_system = (
            f"{system_prompt}\n\n"
            "输出 JSON 必须严格匹配以下 JSON Schema：\n"
            f"{schema_json}"
        )
        endpoint = f"{self.base_url}/chat/completions"
        payload = {
            "model": self.model,
            "temperature": self.temperature,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": enriched_system},
                {"role": "user", "content": user_prompt},
            ],
        }
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        owns_client = self._client is None
        client = (
            self._client
            if self._client is not None
            else httpx.AsyncClient(timeout=self.timeout_seconds)
        )
        try:
            response = await client.post(endpoint, json=payload, headers=headers)
            response.raise_for_status()
            try:
                body = response.json()
            except ValueError as exc:
                raise CuratorError(
                    f"OpenAI-compatible endpoint returned invalid JSON (HTTP {response.status_code})"
                ) from exc
        finally:
            if owns_client:
                await client.aclose()

        if not isinstance(body, dict):
            raise CuratorError("OpenAI-compatible response payload must be a JSON object")

        choices = body.get("choices")
        if not isinstance(choices, list) or not choices:
            raise CuratorError("OpenAI-compatible response missing 'choices'")

        first_choice = choices[0]
        if not isinstance(first_choice, dict):
            raise CuratorError("Invalid choice entry in OpenAI-compatible response")

        message = first_choice.get("message")
        if not isinstance(message, dict):
            raise CuratorError("OpenAI-compatible response missing 'message'")

        content = message.get("content")
        if not isinstance(content, str) or not content.strip():
            raise CuratorError("OpenAI-compatible response returned empty message content")

        return _parse_llm_draft(content)


def _dedupe_sources(raw_sources: Sequence[str], fallback_source: str) -> list[str]:
    seen: set[str] = set()
    cleaned: list[str] = []
    for src in raw_sources:
        name = str(src or "").strip()
        if name and name not in seen:
            seen.add(name)
            cleaned.append(name)
    if not cleaned:
        cleaned.append(fallback_source)
    return cleaned


def _resolve_grounded_article(
    item: LLMCuratedItem,
    by_norm_url: dict[str, RawArticle],
    articles: Sequence[RawArticle],
) -> Optional[RawArticle]:
    norm_item_url = normalize_url(item.url)
    if norm_item_url and norm_item_url in by_norm_url:
        return by_norm_url[norm_item_url]

    item_sources = {s.strip() for s in item.sources if s and s.strip()}
    if not item_sources:
        return None

    best_match: Optional[RawArticle] = None
    best_score = (0.0, 0.0)
    for raw in articles:
        if raw.source_name not in item_sources:
            continue
        sim = title_similarity(raw.title, item.title)
        if sim >= _FALLBACK_GROUNDING_SIMILARITY:
            score = (sim, float(raw.weight))
            if score > best_score:
                best_score = score
                best_match = raw
    return best_match


def _convert_and_ground_items(
    draft_items: Sequence[LLMCuratedItem],
    category: Literal["ai_tech", "world_politics"],
    by_norm_url: dict[str, RawArticle],
    articles: Sequence[RawArticle],
    seen_urls: set[str],
) -> list[CuratedItem]:
    result: list[CuratedItem] = []
    for item in draft_items:
        title = item.title.strip()
        summary = item.summary.strip()
        if not title or not summary:
            continue

        matched_raw = _resolve_grounded_article(item, by_norm_url, articles)
        if matched_raw is None:
            logger.warning(
                "Dropping ungrounded curated item %r (url=%r)",
                title,
                item.url,
            )
            continue

        canonical_norm = normalize_url(matched_raw.url)
        if not canonical_norm or canonical_norm in seen_urls:
            continue
        seen_urls.add(canonical_norm)

        sources = _dedupe_sources(item.sources, matched_raw.source_name)
        result.append(
            CuratedItem(
                title=title,
                summary=summary,
                category=category,
                sources=sources,
                url=matched_raw.url,
                published_at=matched_raw.published_at.isoformat(),
            )
        )
    return result


def finalize_curated_report(
    draft: LLMCuratedDraft,
    articles: Sequence[RawArticle],
    date_str: str,
    filters: FilterConfig,
    tz_name: str = "Asia/Shanghai",
    max_card_chars: int = 18,
) -> CuratedReport:
    """Ground URLs, deduplicate items, enforce category/total bounds, and build WeChat card fields."""
    by_norm_url: dict[str, RawArticle] = {}
    for raw in articles:
        norm_u = normalize_url(raw.url)
        if norm_u and norm_u not in by_norm_url:
            by_norm_url[norm_u] = raw

    seen_urls: set[str] = set()
    ai_tech = _convert_and_ground_items(
        draft.ai_tech,
        "ai_tech",
        by_norm_url,
        articles,
        seen_urls,
    )
    world_politics = _convert_and_ground_items(
        draft.world_politics,
        "world_politics",
        by_norm_url,
        articles,
        seen_urls,
    )

    if len(ai_tech) + len(world_politics) == 0:
        raise CuratorError("No valid grounded items remained after post-processing")

    ai_tech = ai_tech[: filters.ai_tech_max]
    world_politics = world_politics[: filters.world_politics_max]

    while len(ai_tech) + len(world_politics) > filters.total_max:
        ai_excess = len(ai_tech) - filters.ai_tech_min
        wp_excess = len(world_politics) - filters.world_politics_min

        if max(ai_excess, wp_excess) > 0:
            if ai_excess > wp_excess:
                ai_tech.pop()
            elif wp_excess > ai_excess:
                world_politics.pop()
            elif len(ai_tech) >= len(world_politics):
                ai_tech.pop()
            else:
                world_politics.pop()
        else:
            if len(ai_tech) >= len(world_politics):
                ai_tech.pop()
            else:
                world_politics.pop()

    total_items = len(ai_tech) + len(world_politics)
    if total_items == 0:
        raise CuratorError("No valid curated items remained after count enforcement")

    highlights = [h.strip() for h in draft.highlights if h and h.strip()]
    if not highlights:
        highlights = [item.title for item in (ai_tech[:2] + world_politics[:2])]

    reading_minutes = max(3, min(5, round(total_items / 4)))

    report_date = datetime.strptime(date_str.strip(), "%Y-%m-%d").date()
    weekday_zh = _WEEKDAYS_ZH[report_date.weekday()]
    date_label = f"{report_date.month}月{report_date.day}日 {weekday_zh}"

    tech_headline_raw = (draft.tech_top_headline or "").strip()
    if not tech_headline_raw:
        tech_headline_raw = ai_tech[0].title if ai_tech else "今日科技动态精选"

    world_headline_raw = (draft.world_top_headline or "").strip()
    if not world_headline_raw:
        world_headline_raw = world_politics[0].title if world_politics else "国内外时政要闻速览"

    summary_label = f"共{total_items}条精选·约{reading_minutes}分钟读完"

    card = WeChatCardFields(
        date=truncate_wechat_field(date_label, max_card_chars),
        tech_top=truncate_wechat_field(tech_headline_raw, max_card_chars),
        world_top=truncate_wechat_field(world_headline_raw, max_card_chars),
        summary=truncate_wechat_field(summary_label, max_card_chars),
    )

    generated_at = datetime.now(ZoneInfo(tz_name)).isoformat()
    return CuratedReport(
        date_str=date_str.strip(),
        highlights=highlights,
        ai_tech=ai_tech,
        world_politics=world_politics,
        card=card,
        reading_minutes=reading_minutes,
        generated_at=generated_at,
    )


def _build_primary_driver(app_config: AppConfig, secrets: SecretsConfig) -> Any:
    ai_cfg = app_config.ai
    if ai_cfg.provider == "gemini":
        assert secrets.gemini_api_key is not None
        return GeminiInteractionsDriver(
            api_key=secrets.gemini_api_key,
            model=ai_cfg.gemini_model,
            temperature=ai_cfg.temperature,
            timeout_seconds=ai_cfg.timeout_seconds,
        )

    assert secrets.openai_api_key is not None
    return OpenAICompatibleDriver(
        api_key=secrets.openai_api_key,
        base_url=secrets.openai_base_url or ai_cfg.openai_base_url,
        model=secrets.openai_model or ai_cfg.openai_model,
        temperature=ai_cfg.temperature,
        timeout_seconds=ai_cfg.timeout_seconds,
    )


async def curate_articles(
    articles: Sequence[RawArticle],
    date_str: str,
    app_config: AppConfig,
    secrets: SecretsConfig,
    *,
    primary_driver: Any | None = None,
    fallback_driver: Any | None = None,
) -> CuratedReport:
    """Run AI curation with retries and optional OpenAI-compatible fallback."""
    if not articles:
        raise CuratorError("Cannot curate an empty article list")

    if primary_driver is None:
        validate_runtime_secrets(
            secrets,
            require_ai=True,
            require_wechat=False,
            ai_provider=app_config.ai.provider,
        )
        active_primary = _build_primary_driver(app_config, secrets)
    else:
        active_primary = primary_driver

    system_prompt, user_prompt = build_curator_prompts(articles, date_str, app_config.filters)
    retryable_errors = (CuratorError, httpx.HTTPError, genai_errors.APIError)

    max_attempts = 1 + max(0, app_config.ai.max_retries)
    last_error: Exception | None = None

    for attempt in range(max_attempts):
        try:
            draft = await active_primary.generate(system_prompt, user_prompt)
            return finalize_curated_report(
                draft,
                articles,
                date_str,
                app_config.filters,
                tz_name=app_config.schedule.timezone,
                max_card_chars=app_config.wechat.max_field_chars,
            )
        except retryable_errors as exc:
            last_error = exc
            logger.warning(
                "Primary AI curator attempt %d/%d failed: %s",
                attempt + 1,
                max_attempts,
                exc,
            )
            if attempt + 1 < max_attempts:
                await asyncio.sleep(float(2**attempt))

    can_fallback = app_config.ai.provider == "gemini" and (
        fallback_driver is not None or bool(secrets.openai_api_key)
    )
    if can_fallback:
        logger.warning("Falling back to OpenAICompatibleDriver after primary retries exhausted")
        if fallback_driver is not None:
            active_fallback = fallback_driver
        else:
            assert secrets.openai_api_key is not None
            active_fallback = OpenAICompatibleDriver(
                api_key=secrets.openai_api_key,
                base_url=secrets.openai_base_url or app_config.ai.openai_base_url,
                model=secrets.openai_model or app_config.ai.openai_model,
                temperature=app_config.ai.temperature,
                timeout_seconds=app_config.ai.timeout_seconds,
            )
        try:
            draft = await active_fallback.generate(system_prompt, user_prompt)
            return finalize_curated_report(
                draft,
                articles,
                date_str,
                app_config.filters,
                tz_name=app_config.schedule.timezone,
                max_card_chars=app_config.wechat.max_field_chars,
            )
        except retryable_errors as fallback_exc:
            raise CuratorError(
                f"Both primary and fallback AI curation failed: primary={last_error}; fallback={fallback_exc}"
            ) from fallback_exc

    if isinstance(last_error, CuratorError):
        raise last_error
    raise CuratorError(f"AI curation failed: {last_error}") from last_error
