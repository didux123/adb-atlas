"""Test helpers for users of the library."""

from collections.abc import Callable

from adb_atlas.ai.schema import NavigatorRequest, NavigatorResponse


class FakeNavigator:
    """Navigator returning canned responses; records every request."""

    def __init__(
        self,
        responses: list[NavigatorResponse]
        | Callable[[NavigatorRequest], NavigatorResponse],
    ) -> None:
        self._responses = responses
        self._index = 0
        self.requests: list[NavigatorRequest] = []

    def decide(self, req: NavigatorRequest) -> NavigatorResponse:
        self.requests.append(req)
        if callable(self._responses):
            return self._responses(req)
        if self._index >= len(self._responses):
            raise AssertionError("FakeNavigator: no more responses")
        resp = self._responses[self._index]
        self._index += 1
        return resp
