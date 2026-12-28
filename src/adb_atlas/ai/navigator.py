"""Navigator backed by LiteLLM (Mistral, Gemini, OpenAI, Anthropic, Ollama, ...)."""

import re
import time
from collections.abc import Sequence

import litellm
from pydantic import ValidationError

from adb_atlas.ai.prompt import build_messages
from adb_atlas.ai.schema import (
    AiAttempt,
    AiCallTrace,
    NavigatorError,
    NavigatorRequest,
    NavigatorResponse,
    PerThreadTrace,
    generated_error,
)
from adb_atlas.contract import GenerateSpec, VariableValue
from adb_atlas.instance import instance_error, invalid_templates, unknown_names
from adb_atlas.templates import literal_leaks

_FENCE = re.compile(
    r"^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL | re.IGNORECASE
)


def _strip_fences(content: str) -> str:
    m = _FENCE.match(content)
    return m.group(1) if m else content.strip()


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


class LiteLLMNavigator(PerThreadTrace):
    def __init__(
        self,
        model: str,
        vision: bool = True,
        max_retries: int = 1,
        temperature: float = 0.0,
        json_mode: bool = True,
    ) -> None:
        super().__init__()  # last_call: trace of the latest decide, per thread
        # Chaîne de modèles séparés par des virgules : le premier qui répond
        # gagne, les suivants servent de repli quand un provider tombe
        # (auth, quota, 5xx, réseau). Un seul modèle = comportement inchangé.
        self.models = [m.strip() for m in model.split(",") if m.strip()] or [model]
        self._model_idx = 0
        self.vision = vision
        self.max_retries = max_retries
        self.temperature = temperature
        self.json_mode = json_mode
        self._send_temperature = True  # False once the provider refused it
        # LiteLLM prints "Provider List" / "Give Feedback" banners to stdout
        litellm.suppress_debug_info = True

    @property
    def model(self) -> str:
        """The active model: the last one that answered, primary at first."""
        return self.models[self._model_idx]

    def decide(self, req: NavigatorRequest) -> NavigatorResponse:
        trace = AiCallTrace(model=self.model)
        self.last_call = trace
        messages = build_messages(req, self.vision)
        text_vars: dict[str, VariableValue] = {
            v.name: v.value for v in req.variables if v.kind == "text" and v.value
        }
        names = {v.name for v in req.variables}
        error = ""
        for _ in range(self.max_retries + 1):
            content = self._complete(messages, trace)
            checked = self._check(content, text_vars, names, req.generatable)
            if isinstance(checked, NavigatorResponse):
                trace.response = checked
                return checked
            error = checked
            trace.attempts[-1].error = checked
            messages = [
                *messages,
                {"role": "assistant", "content": content or "(empty)"},
                {
                    "role": "user",
                    "content": f"{error}\nReply again with the corrected JSON only.",
                },
            ]
        raise NavigatorError(
            f"No valid response after {self.max_retries + 1} attempts: {error}"
        )

    def _complete(self, messages: list[dict], trace: AiCallTrace) -> str:
        """One answer's text across the model chain. A provider rejecting the
        JSON-mode params gets a free param-less retry, remembered for this
        navigator (json_mode turned off). One rejecting only the temperature
        (reasoning models) gets a free retry without it first, remembered too:
        JSON mode is kept. A provider that stays down (auth, quota, 5xx,
        réseau) advances to the next model of the chain — sticky: the working
        model is kept for the following steps, the dead one is not re-tried
        at every call."""
        while True:
            try:
                return self._complete_one(messages, trace)
            except NavigatorError:
                if self._model_idx >= len(self.models) - 1:
                    raise
                self._model_idx += 1
                # Le refus de température est une bizarrerie du modèle mort,
                # pas du suivant : le drapeau repart à zéro.
                self._send_temperature = True
                trace.model = self.model

    def _complete_one(self, messages: list[dict], trace: AiCallTrace) -> str:
        plain = not self.json_mode
        while True:
            attempt = AiAttempt()
            trace.attempts.append(attempt)
            started = time.monotonic()
            try:
                resp = self._call(messages, plain)
                content = resp.choices[0].message.content or ""
            except Exception as exc:
                attempt.error = f"{type(exc).__name__}: {exc}"
                attempt.latency_ms = _ms(started)
                rejected = isinstance(
                    exc, litellm.UnsupportedParamsError | litellm.BadRequestError
                )
                if (
                    rejected
                    and not plain
                    and self._send_temperature
                    and "temperature" in str(exc).lower()
                ):
                    self._send_temperature = False  # free retry too
                    continue
                if rejected and not plain:
                    plain = True  # free retry, not counted in max_retries
                    continue
                raise NavigatorError(f"LLM call failed: {exc}") from exc
            attempt.latency_ms = _ms(started)
            attempt.raw_response = content
            if plain and self.json_mode:  # the plain call worked: params were the issue
                self.json_mode = False
            return content

    def _call(self, messages: list[dict], plain: bool):
        kwargs: dict = {"model": self.model, "messages": messages, "drop_params": True}
        if not plain:
            kwargs["response_format"] = {"type": "json_object"}
            if self._send_temperature:
                kwargs["temperature"] = self.temperature
        return litellm.completion(**kwargs)

    @staticmethod
    def _check(
        content: str,
        text_vars: dict[str, VariableValue],
        names: set[str],
        generatable: Sequence[GenerateSpec] = (),
    ) -> NavigatorResponse | str:
        try:
            out = NavigatorResponse.model_validate_json(_strip_fences(content))
        except ValidationError as exc:
            return f"Your response is not valid JSON for the schema: {exc}"
        leaked: list[str] = []
        for action in out.actions:
            if action.text_template:
                for name in literal_leaks(action.text_template, text_vars):
                    if name not in leaked:
                        leaked.append(name)
        if leaked:
            listed = ", ".join(leaked)
            return (
                "Your text_template contains the literal value of variable(s) "
                f"{listed}. Use the {{name}} template instead of the value."
            )
        bad = invalid_templates(out.instance_templates(), names)
        if bad and not unknown_names(bad):  # a name nobody gave: the engine's call
            return instance_error(bad)
        problem = generated_error(out, generatable)
        if problem is not None:
            return problem
        return out
