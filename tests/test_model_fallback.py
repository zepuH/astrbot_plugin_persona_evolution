import asyncio
import unittest

from astrbot_plugin_persona_evolution.model_fallback import ScanModel


class RateLimitError(Exception):
    status_code = 429


class RequestError(Exception):
    status_code = 400


class TestScanModel(unittest.IsolatedAsyncioTestCase):
    def build(self, responses, *, backup="backup", timeout=1):
        self.calls = []
        self.events = []
        responses = iter(responses)

        async def request(provider, system, prompt, controlled_retry):
            self.calls.append((provider, prompt, controlled_retry))
            answer = next(responses)
            if isinstance(answer, BaseException):
                raise answer
            if answer is None:
                await asyncio.Future()
            return answer

        return ScanModel(
            request, "main", backup, lambda *event: self.events.append(event),
            timeout=timeout, retry_delay=0,
        )

    async def test_temporary_error_retries_primary_once_and_can_recover(self):
        model = self.build([RateLimitError(), "[]", "[]"])
        self.assertEqual(await model("system", "reflection"), "[]")
        self.assertEqual(await model("system", "review"), "[]")
        self.assertEqual(self.calls, [
            ("main", "reflection", True), ("main", "reflection", True), ("main", "review", True),
        ])
        self.assertEqual([mode for _, mode, _ in self.events], ["primary", "retry", "primary"])

    async def test_switch_keeps_backup_for_the_remaining_scan(self):
        model = self.build([ConnectionError(), RateLimitError(), "[]", "[]"])
        await model("system", "reflection")
        await model("system", "review")
        self.assertEqual([c[:2] for c in self.calls], [
            ("main", "reflection"), ("main", "reflection"), ("backup", "reflection"), ("backup", "review"),
        ])
        self.assertEqual(self.events[-1], ("backup", "fallback", "temporary"))

    async def test_timeout_bypasses_primary_retry(self):
        model = self.build([None, "[]"], timeout=0.01)
        await model("system", "reflection")
        self.assertEqual([provider for provider, _, _ in self.calls], ["main", "backup"])
        self.assertEqual(self.events[-1], ("backup", "fallback", "timeout"))

    async def test_invalid_format_can_switch_but_empty_list_is_valid(self):
        model = self.build(['{"proposal":1}', "not json", "[]"])
        self.assertEqual(await model("system", "reflection"), "[]")
        self.assertEqual(self.events[-1], ("backup", "fallback", "invalid_output"))
        model = self.build(["[]"])
        self.assertEqual(await model("system", "reflection"), "[]")
        self.assertEqual(self.calls, [("main", "reflection", True)])

    async def test_permanent_bad_request_and_cancellation_do_not_switch(self):
        for error in (RequestError(), asyncio.CancelledError()):
            model = self.build([error])
            with self.assertRaises(type(error)):
                await model("system", "reflection")
            self.assertEqual([provider for provider, _, _ in self.calls], ["main"])

    async def test_no_alternate_keeps_the_host_retry_policy(self):
        for value in ("", "main"):
            model = self.build([RateLimitError()], backup=value)
            with self.assertRaises(RateLimitError):
                await model("system", "reflection")
            self.assertEqual(self.calls, [("main", "reflection", False)])

    async def test_alternate_failure_stops_the_scan(self):
        model = self.build([TimeoutError(), RateLimitError()])
        with self.assertRaises(RateLimitError):
            await model("system", "reflection")
        self.assertEqual([provider for provider, _, _ in self.calls], ["main", "backup"])
