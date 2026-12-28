"""Unit tests for src/article_extractor.py."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from src.article_extractor import (
    contains_antibot_or_paywall,
    enrich_report_with_full_text,
    extract_paragraphs_from_html,
    is_google_news_url,
    is_mostly_english,
    is_valid_full_text,
)
from src.config_loader import (
    AIConfig,
    AppConfig,
    FeedSource,
    FilterConfig,
    ScheduleConfig,
    SecretsConfig,
    WeChatConfig,
)
from src.curator import CuratedItem, CuratedReport, WeChatCardFields
from src.fetcher import RawArticle


def _make_config() -> AppConfig:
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
        filters=FilterConfig(),
        ai=AIConfig(provider="gemini", gemini_model="gemini-helium"),
        wechat=WeChatConfig(),
    )


def test_antibot_and_paywall_detection_rejects_waf_and_short_stubs() -> None:
    waf_paras = [
        "火山引擎",
        "正在进行安全检测...",
        "为保障您的访问安全，系统正在检测当前网络环境，该过程通常需要几秒钟，请耐心等待",
    ]
    assert contains_antibot_or_paywall(waf_paras) is True
    assert is_valid_full_text(waf_paras) is False

    paywall_paras = [
        "Global markets reacted to new tariff announcements on Tuesday.",
        "Subscribe to continue reading this article or sign in to your account.",
    ]
    assert contains_antibot_or_paywall(paywall_paras) is True
    assert is_valid_full_text(paywall_paras) is False

    valid_zh = [
        "国家统计局与多部门今日联合发布最新季度宏观经济与高技术制造业运行数据，显示先进制造与算力基础设施投资保持较快增长态势，多项核心指标优于市场预期。" * 2,
        "业内分析人士指出，随着新一代人工智能大模型在工业质检、供应链协同与软件研发等场景加速渗透，企业级数字化投入正从试点验证迈向规模化投产阶段。" * 2,
    ]
    assert contains_antibot_or_paywall(valid_zh) is False
    assert is_valid_full_text(valid_zh, summary="简短两句话摘要。") is True
    assert is_mostly_english(valid_zh) is False


def test_google_news_url_detection_and_html_extraction() -> None:
    assert is_google_news_url("https://news.google.com/rss/articles/CBMiTkFVX3lx?oc=5") is True
    assert is_google_news_url("https://www.qbitai.com/2026/12/12345.html") is False

    sample_html = """
    <html><body>
      <nav>首页 科技 财经 登录</nav>
      <article>
        <h1>国产开源多模态大模型迎来重要架构升级</h1>
        <p>今日，国内多家人工智能研究团队联合发布了新一代原生多模态开源架构，在视觉理解、长文档解析以及跨模态代码生成任务上取得了显著突破，推理延迟较上一代降低近四成。</p>
        <p>据技术白皮书披露，研发团队通过动态分辨率视觉编码与混合专家路由协同优化，有效解决了高分辨率图像输入导致的显存激增痛点，使得单张主流显卡即可流畅部署。</p>
        <p>目前模型权重与完整推理框架已在开源社区同步上线，并采用宽松商用许可协议，预计将进一步降低中小企业构建行业垂直智能体的算力与工程门槛。</p>
      </article>
      <footer>版权所有 客服热线</footer>
    </body></html>
    """
    paras = extract_paragraphs_from_html(sample_html, url="https://example.com/news/1")
    assert is_valid_full_text(paras, summary="国内研究团队发布多模态开源新架构。") is True
    assert any("动态分辨率视觉编码" in p for p in paras)


@pytest.mark.asyncio
async def test_enrich_report_full_text_rss_web_waf_hide_and_en_translation() -> None:
    now = datetime(2026, 12, 29, 0, 30, tzinfo=timezone.utc)
    zh_rss_body = (
        "量子位完整正文第一段：今日开源社区正式迎来全新一代端侧推理引擎升级，支持在普通消费级显卡与笔记本电脑上高速运行百亿参数推理模型，首字延迟缩短至百毫秒以内。\n\n"
        "量子位完整正文第二段：工程团队针对稀疏激活与量化算子进行了底层重写，在长上下文多轮对话测试中显存占用下降超过百分之四十，并同步开放了跨平台部署工具链。\n\n"
        "量子位完整正文第三段：多家智能硬件与软件厂商宣布将在下月推出的桌面助手产品中直接集成该引擎，推动本地隐私优先的个人智能体普及。"
    )
    en_web_html = """
    <html><body><article>
      <p>OpenAI announced a major upgrade to its developer platform on Monday, introducing lower latency structured reasoning endpoints and deeper tool orchestration primitives for enterprise workflows.</p>
      <p>Engineering leaders explained that the new runtime cuts average multi-step agent execution overhead by nearly thirty-five percent while maintaining strict schema conformance across complex API integrations.</p>
      <p>Early enterprise adopters across financial analytics and software engineering reported faster iteration cycles and significantly more predictable production costs during the closed beta period.</p>
    </article></body></html>
    """
    waf_html = """
    <html><body>
      <p>火山引擎</p>
      <p>正在进行安全检测...</p>
      <p>为保障您的访问安全，系统正在检测当前网络环境，该过程通常需要几秒钟，请耐心等待</p>
    </body></html>
    """

    raw_articles = [
        RawArticle(
            title="端侧推理引擎重大开源升级",
            url="https://www.qbitai.com/2026/12/engine.html",
            source_name="量子位",
            category="ai_tech",
            lang="zh",
            published_at=now,
            summary_text="端侧推理引擎迎来开源升级。",
            full_rss_text=zh_rss_body,
        ),
        RawArticle(
            title="OpenAI upgrades developer reasoning platform",
            url="https://openai.com/news/dev-platform",
            source_name="OpenAI News",
            category="ai_tech",
            lang="en",
            published_at=now,
            summary_text="OpenAI introduced lower latency reasoning endpoints.",
            full_rss_text="",
        ),
        RawArticle(
            title="某站点遭遇反爬安全验证测试",
            url="https://blocked.example.com/p/999",
            source_name="36氪",
            category="world_politics",
            lang="zh",
            published_at=now,
            summary_text="该条目源站返回火山引擎安全检测页，应自动隐藏阅读全文按钮。",
            full_rss_text="",
        ),
    ]

    report = CuratedReport(
        date_str="2026-12-29",
        highlights=["端侧推理与开发者平台同步升级。"],
        ai_tech=[
            CuratedItem(
                title="端侧推理引擎迎来重大开源升级",
                summary="开源社区发布新一代端侧推理引擎，大幅降低百亿模型本地运行门槛。",
                category="ai_tech",
                sources=["量子位"],
                url="https://www.qbitai.com/2026/12/engine.html",
            ),
            CuratedItem(
                title="OpenAI 升级开发者推理平台与工具编排能力",
                summary="OpenAI 推出更低延迟的结构化推理接口，多步智能体执行开销降低约 35%。",
                category="ai_tech",
                sources=["OpenAI News"],
                url="https://openai.com/news/dev-platform",
            ),
        ],
        world_politics=[
            CuratedItem(
                title="反爬拦截站点摘要正常展示但隐藏全文入口",
                summary="当源网页触发反爬安全验证时，列表保留精选摘要但不显示阅读全文按钮。",
                category="world_politics",
                sources=["36氪"],
                url="https://blocked.example.com/p/999",
            ),
        ],
        card=WeChatCardFields(
            date="12月29日 周二",
            tech_top="端侧推理引擎重大升级",
            world_top="反爬拦截处理测试",
            summary="共3条精选·约3分钟读完",
        ),
        reading_minutes=3,
        generated_at="2026-12-29T08:40:00+08:00",
    )

    def http_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "openai.com":
            return httpx.Response(200, text=en_web_html, headers={"content-type": "text/html; charset=utf-8"})
        if request.url.host == "blocked.example.com":
            return httpx.Response(200, text=waf_html, headers={"content-type": "text/html; charset=utf-8"})
        raise AssertionError(f"Unexpected HTTP fetch for {request.url} (RSS item should not re-fetch web)")

    class FakeGenAIClient:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []
            self.aio = SimpleNamespace(interactions=SimpleNamespace(create=self._create))

        async def _create(self, **kwargs: Any) -> Any:
            self.calls.append(kwargs)
            payload = json.loads(kwargs["input"])
            assert len(payload) == 1
            item_id = payload[0]["item_id"]
            translated = {
                "articles": [
                    {
                        "item_id": item_id,
                        "paragraphs": [
                            "OpenAI 周一宣布对其开发者平台进行重大升级，正式推出更低延迟的结构化推理端点，并为企业级工作流提供更深度的工具编排原语。",
                            "工程团队负责人介绍称，全新运行时在严格保障复杂 API JSON Schema 输出一致性的同时，将多步智能体（AI Agent）的平均执行开销降低了近 35%。",
                            "来自金融分析与软件工程领域的早期企业客户在内测期间反馈称，新接口显著加快了产品迭代周期，并让大规模生产部署成本变得更加可控和可预测。",
                        ],
                    }
                ]
            }
            return SimpleNamespace(
                status="completed",
                output_text=json.dumps(translated, ensure_ascii=False),
            )

    fake_genai = FakeGenAIClient()
    cfg = _make_config()
    secrets = SecretsConfig(gemini_api_key="fake-key")

    async with httpx.AsyncClient(transport=httpx.MockTransport(http_handler)) as client:
        enriched = await enrich_report_with_full_text(
            report,
            raw_articles,
            cfg,
            secrets,
            http_client=client,
            genai_client=fake_genai,
            decode_gnews=False,
        )

    # Item 0: Chinese full text directly from RSS (0 HTTP call)
    assert enriched.ai_tech[0].has_full_text is True
    assert enriched.ai_tech[0].is_translated_full_text is False
    assert len(enriched.ai_tech[0].full_text_paragraphs) == 3

    # Item 1: English web HTML extracted + translated to Chinese + original English preserved
    assert enriched.ai_tech[1].has_full_text is True
    assert enriched.ai_tech[1].is_translated_full_text is True
    assert len(enriched.ai_tech[1].full_text_paragraphs) == 3
    assert "OpenAI 周一宣布" in enriched.ai_tech[1].full_text_paragraphs[0]
    assert len(enriched.ai_tech[1].original_en_paragraphs) == 3
    assert len(fake_genai.calls) == 1

    # Item 2: WAF challenge page detected -> has_full_text is False (button will be hidden!)
    assert enriched.world_politics[0].has_full_text is False
    assert enriched.world_politics[0].full_text_paragraphs == []
