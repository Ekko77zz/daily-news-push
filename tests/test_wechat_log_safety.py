"""Regression tests: no credentials or provider response bodies in diagnostics."""

import logging
import unittest

import httpx

from src.config_loader import SecretsConfig, WeChatConfig
from src.curator import CuratedReport, WeChatCardFields
from src.notifier import WeChatAPIError, send_alert, send_daily_report, send_template_message


APP_ID = "fake_app_id_sensitive"
APP_SECRET = "fake_app_secret_sensitive"
STALE = "fake_stale_token_sensitive"
TOKEN = "fake_new_token_sensitive"


class WeChatLogSafetyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        levels = {name: logging.getLogger(name).level for name in ("httpx", "httpcore")}
        self.addCleanup(lambda: [logging.getLogger(name).setLevel(level) for name, level in levels.items()])
        self.secrets = SecretsConfig(
            wechat_app_id=APP_ID, wechat_app_secret=APP_SECRET,
            wechat_openid="fake-user", wechat_template_id="fake-template",
        )
        self.cfg = WeChatConfig()
        self.report = CuratedReport(
            date_str="2026-12-30", highlights=["test"],
            ai_tech=[], world_politics=[], reading_minutes=1,
            generated_at="2026-12-30T08:40:00+08:00",
            card=WeChatCardFields(date="test", tech_top="test", world_top="test", summary="test"),
        )

    def assert_safe(self, logs):
        content = "\n".join(logs)
        for value in (APP_ID, APP_SECRET, STALE, TOKEN):
            self.assertNotIn(value, content)
        self.assertNotIn("access_token=", content)
        self.assertNotIn("secret=", content)

    async def test_daily_and_alert_success_do_not_log_urls_or_response(self):
        def handler(request):
            if request.url.path.endswith("/token"):
                self.assertEqual(request.url.params["secret"], APP_SECRET)
                return httpx.Response(200, json={"access_token": TOKEN})
            self.assertEqual(request.url.params["access_token"], TOKEN)
            return httpx.Response(200, json={"errcode": 0, "msgid": 123, "errmsg": TOKEN})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with self.assertLogs(level="DEBUG") as logs:
                result = await send_daily_report(self.report, "https://example.com/report", self.secrets, self.cfg, client=client)
                self.assertEqual(result["msgid"], 123)
                result = await send_alert("test", "2026-12-30", "https://example.com/run", self.secrets, self.cfg, client=client)
                self.assertEqual(result["msgid"], 123)
        self.assert_safe(logs.output)
        self.assertIn("HTTP 200", "\n".join(logs.output))

    async def test_retry_and_provider_error_never_print_echoed_token(self):
        calls = []
        def handler(request):
            if request.url.path.endswith("/token"):
                return httpx.Response(200, json={"access_token": TOKEN})
            calls.append(request.url.params["access_token"])
            return httpx.Response(200, json={"errcode": 40001, "errmsg": f"echo {STALE} {TOKEN} {APP_SECRET}"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with self.assertLogs(level="DEBUG") as logs:
                try:
                    await send_template_message(
                        client, api_base=self.cfg.api_base, app_id=APP_ID,
                        app_secret=APP_SECRET, payload={}, cached_token=STALE,
                    )
                except WeChatAPIError as exc:
                    self.assertEqual(exc.errcode, 40001)
                    logging.getLogger(__name__).exception("caught provider error: %s", exc)
                else:
                    self.fail("expected provider error")
        self.assertEqual(calls, [STALE, TOKEN])
        self.assert_safe(logs.output)

    async def test_network_failure_hides_full_url_in_exception_and_traceback(self):
        def handler(request):
            raise httpx.ConnectError(f"cannot connect to {request.url}", request=request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with self.assertLogs(level="DEBUG") as logs:
                for cached in (None, TOKEN):
                    try:
                        await send_template_message(
                            client, api_base=self.cfg.api_base, app_id=APP_ID,
                            app_secret=APP_SECRET, payload={}, cached_token=cached,
                        )
                    except WeChatAPIError as exc:
                        self.assertEqual(exc.errcode, -1)
                        logging.getLogger(__name__).exception("caught transport error: %s", exc)
                    else:
                        self.fail("expected network error")
        self.assert_safe(logs.output)

    async def test_bad_response_does_not_trace_raw_response_content(self):
        for body in (httpx.Response(200, content=TOKEN), httpx.Response(200, json={"errcode": TOKEN})):
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: body)) as client:
                with self.assertLogs(level="DEBUG") as logs:
                    try:
                        await send_template_message(
                            client, api_base=self.cfg.api_base, app_id=APP_ID,
                            app_secret=APP_SECRET, payload={}, cached_token=TOKEN,
                        )
                    except WeChatAPIError as exc:
                        logging.getLogger(__name__).exception("caught response error: %s", exc)
                    else:
                        self.fail("expected response error")
                self.assert_safe(logs.output)

    async def test_notify_pipeline_omits_raw_success_response(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from src import main

        with patch.object(main, "send_daily_report", AsyncMock(return_value={
            "errcode": 0, "msgid": 123, "errmsg": TOKEN,
        })):
            with self.assertLogs(level="DEBUG") as logs:
                main.configure_logging()
                result = await main._notify_pipeline(
                    SimpleNamespace(wechat=self.cfg), self.secrets, self.report,
                    "https://example.com/report", skip_page_check=True, no_wait=True,
                )
        self.assertEqual(result["msgid"], 123)
        self.assert_safe(logs.output)
        self.assertIn("WeChat daily report sent successfully", "\n".join(logs.output))
