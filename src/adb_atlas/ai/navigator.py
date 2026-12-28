"""Navigator backed by LiteLLM (Mistral, Gemini, OpenAI, Anthropic, Ollama, ...)."""

import logging
import re
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass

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

logger = logging.getLogger(__name__)

_FENCE = re.compile(
    r"^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL | re.IGNORECASE
)


def _strip_fences(content: str) -> str:
    m = _FENCE.match(content)
    return m.group(1) if m else content.strip()


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


@dataclass
class _ModelQuirks:
    """Bizarreries apprises d'un modèle PRÉCIS (refus de la température,
    refus du mode JSON) : elles ne fuient jamais vers un autre modèle de
    la chaîne, ni par un repli, ni par une écriture concurrente."""

    send_temperature: bool = True
    json_mode: bool = True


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
        # Dédoublonnée : re-tenter le même provider mort ne sert à rien.
        self.models = list(dict.fromkeys(m.strip() for m in model.split(",") if m.strip()))
        if not self.models:
            raise ValueError(
                "model string contains no model names (got: %r)" % (model,)
            )
        self._model_idx = 0
        # Un navigator est partagé entre threads (un Atlas, plusieurs runs) :
        # l'avancée dans la chaîne — seule mutation de repli — est sous verrou.
        self._chain_lock = threading.Lock()
        self.vision = vision
        self.max_retries = max_retries
        self.temperature = temperature
        # État par modèle : chaque modèle garde SES bizarreries, initialisées
        # des réglages du constructeur.
        self._quirks: dict[str, _ModelQuirks] = {
            m: _ModelQuirks(json_mode=json_mode) for m in self.models
        }
        # LiteLLM prints "Provider List" / "Give Feedback" banners to stdout
        litellm.suppress_debug_info = True

    @property
    def model(self) -> str:
        """The active model: the last one that answered, primary at first."""
        return self.models[self._model_idx]

    @property
    def json_mode(self) -> bool:
        """JSON mode of the active model (a provider may have refused it)."""
        return self._quirks[self.model].json_mode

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
        navigator (json_mode turned off for THAT model). One rejecting only
        the temperature (reasoning models) gets a free retry without it
        first, remembered too: JSON mode is kept. A provider that stays down
        (auth, quota, 5xx, réseau) advances to the next model of the chain —
        sticky: the working model is kept for the following steps, the dead
        one is not re-tried at every call. Thread contract: a thread failing on a model the chain has
        already left replays on the current sticky model; the advance
        itself is atomic."""
        while True:
            try:
                return self._complete_one(messages, trace)
            except NavigatorError as exc:
                failed_model = getattr(exc, "failed_model", None)
                with self._chain_lock:
                    if failed_model is not None and failed_model != self.model:
                        # Un autre thread a déjà fait avancer la chaîne :
                        # on rejoue sur le modèle sticky courant (sain).
                        trace.model = self.model
                        continue
                    if self._model_idx >= len(self.models) - 1:
                        raise
                    dead = self.model
                    self._model_idx += 1
                    trace.model = self.model
                    alive = self.model
                logger.warning(
                    "model %s failed, falling back to %s", dead, alive
                )

    def _complete_one(self, messages: list[dict], trace: AiCallTrace) -> str:
        # Modèle résolu UNE fois par _complete_one : une bascule concurrente
        # ne peut pas changer de modèle au milieu des retries paramètres.
        model = self.model
        quirks = self._quirks[model]
        plain = not quirks.json_mode
        while True:
            attempt = AiAttempt()
            trace.attempts.append(attempt)
            started = time.monotonic()
            try:
                resp = self._call(model, messages, plain, quirks.send_temperature)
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
                    and quirks.send_temperature
                    and "temperature" in str(exc).lower()
                ):
                    quirks.send_temperature = False  # free retry too
                    continue
                if rejected and not plain:
                    plain = True  # free retry, not counted in max_retries
                    continue
                nav_error = NavigatorError(f"LLM call failed: {exc}")
                nav_error.failed_model = model
                raise nav_error from exc
            attempt.latency_ms = _ms(started)
            attempt.raw_response = content
            if plain and quirks.json_mode:  # the plain call worked: params were the issue
                quirks.json_mode = False
            return content

    def _call(
        self, model: str, messages: list[dict], plain: bool, send_temperature: bool
    ):
        kwargs: dict = {"model": model, "messages": messages, "drop_params": True}
        if not plain:
            kwargs["response_format"] = {"type": "json_object"}
            if send_temperature:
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
