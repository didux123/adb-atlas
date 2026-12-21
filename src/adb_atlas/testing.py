"""Test helpers for users of the library."""

from collections.abc import Callable

from adb_atlas.ai.schema import (
    AiAttempt,
    AiCallTrace,
    NavigatorRequest,
    NavigatorResponse,
)


class FakeNavigator:
    """Navigator returning canned responses; records every request and a trace."""

    model = "fake"

    def __init__(
        self,
        responses: list[NavigatorResponse]
        | Callable[[NavigatorRequest], NavigatorResponse],
    ) -> None:
        self._responses = responses
        self._index = 0
        self.requests: list[NavigatorRequest] = []
        self.last_call: AiCallTrace | None = None

    def decide(self, req: NavigatorRequest) -> NavigatorResponse:
        self.requests.append(req)
        self.last_call = AiCallTrace(model=self.model)
        try:
            resp = self._next(req)
        except Exception as exc:
            self.last_call.attempts.append(AiAttempt(error=str(exc)))
            raise
        self.last_call.attempts.append(AiAttempt(raw_response=resp.model_dump_json()))
        self.last_call.response = resp
        return resp

    def _next(self, req: NavigatorRequest) -> NavigatorResponse:
        if callable(self._responses):
            return self._responses(req)
        if self._index >= len(self._responses):
            raise AssertionError("FakeNavigator: no more responses")
        resp = self._responses[self._index]
        self._index += 1
        return resp
