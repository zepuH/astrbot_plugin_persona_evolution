"""Retry and switch the model for one persona scan."""
import asyncio

from .evolution.reflection import parse_array


class ModelResponseError(ValueError):
    """The model did not return a readable JSON array."""


def failure_kind(error):
    name = type(error).__name__
    status = next((value for field in ("status_code", "status", "code")
                   if type(value := getattr(error, field, None)) is int), None)
    if status is None:
        status = getattr(getattr(error, "response", None), "status_code", None)
    if isinstance(error, TimeoutError) or "Timeout" in name or status in (408, 504):
        return "timeout"
    if isinstance(error, ModelResponseError):
        return "invalid_output"
    if name in {"ProviderNotFoundError", "ChatProviderNotFoundError"} or status in (401, 403, 404):
        return "unavailable"
    if (isinstance(error, ConnectionError) or name in {
        "APIConnectionError", "ConnectError", "ReadError", "RemoteProtocolError",
    } or status in (409, 429) or (type(status) is int and 500 <= status < 600)):
        return "temporary"
    return None


class ScanModel:
    def __init__(self, request, primary, backup, on_model, *, timeout=180, retry_delay=0.35):
        self.request = request
        self.primary = primary
        self.backup = backup if backup != primary else ""
        self.on_model = on_model
        self.timeout = timeout
        self.retry_delay = retry_delay
        self.switch_reason = None

    async def _answer(self, provider, system, prompt):
        text = await self.request(provider, system, prompt, bool(self.backup))
        if self.backup:
            try:
                if not isinstance(text, str):
                    raise ValueError("Missing response text")
                parse_array(text)
            except ValueError as error:
                raise ModelResponseError("模型未返回可读取的提案数据。") from error
        return text

    async def _primary_answer(self, system, prompt):
        try:
            return await self._answer(self.primary, system, prompt)
        except Exception as error:
            if failure_kind(error) not in {"temporary", "invalid_output"}:
                raise
        self.on_model(self.primary, "retry", None)
        await asyncio.sleep(self.retry_delay)
        return await self._answer(self.primary, system, prompt)

    async def __call__(self, system, prompt):
        if not self.backup:
            self.on_model(self.primary, "primary", None)
            async with asyncio.timeout(self.timeout):
                return await self._answer(self.primary, system, prompt)
        if self.switch_reason is None:
            self.on_model(self.primary, "primary", None)
            try:
                async with asyncio.timeout(self.timeout):
                    return await self._primary_answer(system, prompt)
            except Exception as error:
                reason = failure_kind(error)
                if reason is None:
                    raise
                self.switch_reason = reason
        self.on_model(self.backup, "fallback", self.switch_reason)
        async with asyncio.timeout(self.timeout):
            return await self._answer(self.backup, system, prompt)
