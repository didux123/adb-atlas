"""Test helpers for users of the library."""

from collections.abc import Callable

from adb_atlas.ai.schema import (
    AiAttempt,
    AiCallTrace,
    NavigatorRequest,
    NavigatorResponse,
    PerThreadTrace,
)


class FakeNavigator(PerThreadTrace):
    """Navigator returning canned responses; records every request and a trace."""

    model = "fake"

    def __init__(
        self,
        responses: list[NavigatorResponse]
        | Callable[[NavigatorRequest], NavigatorResponse],
    ) -> None:
        super().__init__()
        self._responses = responses
        self._index = 0
        self.requests: list[NavigatorRequest] = []

    def decide(self, req: NavigatorRequest) -> NavigatorResponse:
        self.requests.append(req)
        trace = self.last_call = AiCallTrace(model=self.model)
        try:
            resp = self._next(req)
        except Exception as exc:
            trace.attempts.append(AiAttempt(error=str(exc)))
            raise
        trace.attempts.append(AiAttempt(raw_response=resp.model_dump_json()))
        trace.response = resp
        return resp

    def _next(self, req: NavigatorRequest) -> NavigatorResponse:
        if callable(self._responses):
            return self._responses(req)
        if self._index >= len(self._responses):
            raise AssertionError("FakeNavigator: no more responses")
        resp = self._responses[self._index]
        self._index += 1
        return resp
