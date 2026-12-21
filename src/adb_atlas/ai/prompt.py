"""Prompt construction (OpenAI-style messages, as used by LiteLLM)."""

import base64
import json

from adb_atlas.ai.schema import NavigatorRequest, NavigatorResponse

SYSTEM_PROMPT = """\
You are the navigation brain of an Android automation tool. You receive a goal, the \
available variables, and what is on the current screen (indexed UI elements, and \
sometimes a screenshot). You answer with the full recipe for THIS screen only.

Return ONLY a JSON object matching this JSON Schema (no prose, no markdown):
{schema}

Rules:
- "actions" is the ordered list of ALL actions to do on this screen to move toward the \
goal: first fill every required field with the right variable, then the action that \
validates or leaves the screen (e.g. Send, Next). Do not plan beyond this screen.
- Reference elements by their "element_index" (the #N shown in the element list). Use \
"rel_point" (x, y in 0..1) only when no element fits (opaque apps).
- For "type_text", "text_template" must use variable templates such as {{contact}}. \
NEVER write a variable's value literally. Secret variables are referenced only by name \
(e.g. {{code}}); you never see their value.
- To send a file/photo: use "push_file" (with "file_var" naming a file variable) BEFORE \
opening a media picker, then pick the first item shown in the picker.
- If a required field has no matching variable, use "need_variable" with "missing" \
(name and description) instead of inventing a value.
- Leave optional fields empty.
- Set "is_obstacle" to true for popups, ads or permission dialogs unrelated to the \
goal; the actions then dismiss them (e.g. tap Close / Not now).
- Set "is_loading" to true for transient screens (spinner, splash); use a single "wait" action.
- Set "goal_reached" to true when the goal is accomplished once your actions are done, \
or already accomplished on this screen. If the goal cannot be achieved, set \
"impossible_reason".
- "screen_name" and "screen_description" describe the screen itself, independent of \
the goal and of variable content (a short, stable name).
- Take the current state into account: skip fields already filled with the right value, \
and do not redo an action already listed in History. "goal_reached": true with an empty \
"actions" list is valid when the goal is already achieved on this screen.
- History lists the actions already done in this run. A Hint, when present, explains a \
problem: "loop" = the previous recipe did not move the screen, try something else; \
"selector not found" = re-identify the elements from the list below; "variables added" = \
new variables are now available.
- Required fields per action type: tap / long_press: element_index or rel_point; \
type_text: element_index + text_template; swipe: direction; launch_app: package; \
push_file: file_var; need_variable: missing; back / home / wait: nothing.
- swipe "direction" is the direction the FINGER moves: "up" scrolls content to reveal items further down a list/feed; "down" reveals items above (back to top / pull to refresh); "left"/"right" move horizontal pagers and carousels.
- Use "field_role" to say what a field is for (e.g. recipient, message body).
"""


def system_prompt() -> str:
    return SYSTEM_PROMPT.format(
        schema=json.dumps(NavigatorResponse.model_json_schema())
    )


def _user_text(req: NavigatorRequest) -> str:
    lines = [f"Goal: {req.goal}", "", "Variables:"]
    if not req.variables:
        lines.append("(none)")
    for v in req.variables:
        lines.append(
            f"- {v.name} ({v.kind})" + (f": {v.value}" if v.value is not None else "")
        )
    lines += ["", f"Previous screen: {req.previous_screen or '(none)'}", "", "History:"]
    lines += [f"- {h}" for h in req.history] or ["(none)"]
    if req.hint:
        lines += ["", f"Hint: {req.hint}"]
    lines += ["", "Elements on screen:"]
    lines += list(req.elements) or ["(none)"]
    return "\n".join(lines)


def build_messages(req: NavigatorRequest, vision: bool) -> list[dict]:
    text = _user_text(req)
    user: dict
    if vision and req.screenshot:
        b64 = base64.b64encode(req.screenshot).decode("ascii")
        user = {
            "role": "user",
            "content": [
                {"type": "text", "text": text},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{b64}"},
                },
            ],
        }
    else:
        user = {"role": "user", "content": text}
    return [{"role": "system", "content": system_prompt()}, user]
