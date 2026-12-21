"""Closed-list queries of a run (spec §5.10): serve, answer, resume the AI.

A query is information, not navigation: never stored in a policy or a transition,
never penalised. Its answer goes to the next AI request (once) and, for
installed_apps / device_info, into the device profile.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from adb_atlas.ai.schema import AiAction, NavigatorResponse
from adb_atlas.contract import Action, Outcome, QueryKind
from adb_atlas.devices import (
    MAX_PROMPT_APPS,
    device_info_from_data,
    installed_packages,
    query_result,
    query_summary,
)
from adb_atlas.engine.discover import HISTORY_SIZE
from adb_atlas.engine.state import ObsContext, Resume

if TYPE_CHECKING:
    from adb_atlas.knowledge.store import AtlasStore, ScreenRecord

NOT_ANSWERED = "not answered by the caller"
MAX_QUERIES_PER_VISIT = 3


class Queries:
    """Mixin of `Run`: the query side of a run."""

    device_id: str
    _store: AtlasStore
    _history: list[str]
    _last_row: int | None
    _query: QueryKind | None  # served, waiting for report()
    _query_row: int | None
    _query_result: dict[str, Any] | None  # for the next AI request
    _queried: bool  # last action was a query: an unchanged screen is expected
    _resume: Resume | None
    _visit_queries: list[QueryKind]  # asked on this screen visit (reset on change)
    _query_line: str | None  # history line of the served query, for its answer

    if TYPE_CHECKING:

        def _known_screen(
            self, ctx: ObsContext, resp: NavigatorResponse
        ) -> ScreenRecord: ...
        def _emit(self, action: Action, ctx: ObsContext | None = None) -> Action: ...

    def _apps_for_ai(self) -> tuple[list[str] | None, int]:
        """Installed packages for the AI request (capped) and how many were left out."""
        packages = installed_packages(self._store.get_device(self.device_id))
        if packages is None:
            return None, 0
        return packages[:MAX_PROMPT_APPS], max(len(packages) - MAX_PROMPT_APPS, 0)

    def _missing_package(self, steps: Iterable[Any]) -> str | None:
        """First launch_app package of `steps` (AI actions or recipe steps) missing
        from this phone's known, non-empty app list."""
        launches = [s.package for s in steps if s.type == "launch_app"]
        if not launches:
            return None
        known = installed_packages(self._store.get_device(self.device_id))
        if not known:
            return None
        return next((pkg for pkg in launches if pkg not in known), None)

    def _query_refused(self, kind: QueryKind | None) -> bool:
        """Same kind again, or too many, on this screen visit."""
        return (
            kind in self._visit_queries
            or len(self._visit_queries) >= MAX_QUERIES_PER_VISIT
        )

    def _take_query_result(self) -> dict[str, Any] | None:
        result, self._query_result = self._query_result, None
        return result

    def _serve_query(
        self,
        ctx: ObsContext,
        resp: NavigatorResponse,
        query: AiAction,
        resume: Resume,
    ) -> Action:
        """Serve the AI's query (other steps of its answer are dropped)."""
        assert query.query is not None
        screen = self._known_screen(ctx, resp)
        action = Action(
            type="query",
            query=query.query,
            source="ai",
            screen_id=screen.id,
            reason=f"{screen.name} — query {query.query}",
        )
        self._emit(action, ctx)
        self._query, self._query_row = query.query, self._last_row
        self._queried = True
        self._resume = resume
        self._visit_queries.append(query.query)
        self._query_line = f"{screen.name}: query {query.query}"
        self._history.append(self._query_line)
        self._history = self._history[-HISTORY_SIZE:]
        return action

    def _note_answer(self, summary: str) -> None:
        """Append the short answer to the query's history line."""
        line, self._query_line = self._query_line, None
        if line is None:
            return
        for i in range(len(self._history) - 1, -1, -1):
            if self._history[i] == line:
                self._history[i] = f"{line} → {summary}"
                return

    def _answer_query(self, outcome: Outcome) -> bool:
        """report() of a served query: True if handled here."""
        kind = self._query
        if kind is None or self._query_row is None or self._last_row != self._query_row:
            return False
        self._query = None
        self._store.update_run_step(
            self._query_row,
            executed=outcome.ok,
            outcome_error=None if outcome.ok else outcome.error,
        )
        if not outcome.ok:  # the AI is told; no policy is involved
            error = outcome.error or "unknown error"
            self._query_result = query_result(kind, None, error=error)
            self._note_answer(query_summary(kind, None, error=error))
            return True
        info = device_info_from_data(kind, outcome.data)
        if info is not None:
            self._store.upsert_device(self.device_id, info)
        self._query_result = query_result(kind, outcome.data)
        self._note_answer(query_summary(kind, outcome.data))
        return True

    def _settle_query(self) -> None:
        """next_step() without report() after a query: the AI hears it failed."""
        if self._query is not None:
            self._query_result = query_result(self._query, None, error=NOT_ANSWERED)
            self._note_answer(query_summary(self._query, None, error=NOT_ANSWERED))
            self._query = None
