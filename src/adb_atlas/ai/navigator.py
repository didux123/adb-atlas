"""Navigator backed by LiteLLM (Mistral, Gemini, OpenAI, Anthropic, Ollama, ...)."""

import re

import litellm
from pydantic import ValidationError

from adb_atlas.ai.prompt import build_messages
from adb_atlas.ai.schema import NavigatorError, NavigatorRequest, NavigatorResponse
from adb_atlas.contract import VariableValue
from adb_atlas.templates import literal_leaks

_FENCE = re.compile(
    r"^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL | re.IGNORECASE
)


def _strip_fences(content: str) -> str:
    m = _FENCE.match(content)
    return m.group(1) if m else content.strip()


class LiteLLMNavigator:
    def __init__(
        self,
        model: str,
        vision: bool = True,
        max_retries: int = 1,
        temperature: float = 0.0,
        json_mode: bool = True,
    ) -> None:
        self.model = model
        self.vision = vision
        self.max_retries = max_retries
        self.temperature = temperature
        self.json_mode = json_mode

    def decide(self, req: NavigatorRequest) -> NavigatorResponse:
        messages = build_messages(req, self.vision)
        text_vars: dict[str, VariableValue] = {
            v.name: v.value for v in req.variables if v.kind == "text" and v.value
        }
        error = ""
        plain = not self.json_mode  # True once response_format/temperature are dropped
        for _ in range(self.max_retries + 1):
            try:
                try:
                    resp = self._call(messages, plain)
                except (litellm.UnsupportedParamsError, litellm.BadRequestError):
                    if plain:
                        raise
                    plain = True  # free retry, not counted in max_retries
                    resp = self._call(messages, plain)
                content = resp.choices[0].message.content or ""
            except Exception as exc:
                raise NavigatorError(f"LLM call failed: {exc}") from exc
            checked = self._check(content, text_vars)
            if isinstance(checked, NavigatorResponse):
                return checked
            error = checked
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

    def _call(self, messages: list[dict], plain: bool):
        kwargs: dict = {"model": self.model, "messages": messages, "drop_params": True}
        if not plain:
            kwargs["response_format"] = {"type": "json_object"}
            kwargs["temperature"] = self.temperature
        return litellm.completion(**kwargs)

    @staticmethod
    def _check(
        content: str, text_vars: dict[str, VariableValue]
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
            names = ", ".join(leaked)
            return (
                "Your text_template contains the literal value of variable(s) "
                f"{names}. Use the {{name}} template instead of the value."
            )
        return out
