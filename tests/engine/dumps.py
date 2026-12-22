"""Small synthetic dumps for the engine tests."""

from __future__ import annotations

from adb_atlas import Atlas, AtlasConfig
from adb_atlas.contract import Action, Observation, Outcome
from adb_atlas.engine.run import Run
from adb_atlas.knowledge.store import AtlasStore
from adb_atlas.screen.parse import iter_nodes, parse_dump

PKG = "com.ex.app"


def node(
    cls: str = "TextView",
    rid: str = "",
    text: str = "",
    desc: str = "",
    *,
    click: bool = False,
    b: tuple[int, int, int, int] = (0, 0, 100, 100),
    kids: str = "",
    **flags: str,
) -> str:
    extra = " ".join(f'{k.replace("_", "-")}="{v}"' for k, v in flags.items())
    return (
        f'<node class="android.widget.{cls}" package="{PKG}" resource-id="{rid}" '
        f'text="{text}" content-desc="{desc}" clickable="{str(click).lower()}" '
        f'bounds="[{b[0]},{b[1]}][{b[2]},{b[3]}]" {extra}>{kids}</node>'
    )


def screen(*nodes: str, **kw) -> Observation:
    fields = {
        "ui_dump": f"<hierarchy>{''.join(nodes)}</hierarchy>",
        "package": PKG,
        "activity": ".Main",
        "screen_size": (1080, 2400),
        "locale": "en-US",
    }
    fields.update(kw)
    return Observation(**fields)


def index(obs: Observation, **attrs: str) -> int:
    for n in iter_nodes(parse_dump(obs.ui_dump)):
        if all(getattr(n, k) == v for k, v in attrs.items()):
            return n.index
    raise LookupError(attrs)


def tapped(obs: Observation, action: Action) -> str:
    """Text or description of the node an action touches."""
    assert action.target is not None
    for n in iter_nodes(parse_dump(obs.ui_dump)):
        if n.bounds == action.target.bounds:
            return n.text or n.content_desc
    raise LookupError(action.target.bounds)


def new_atlas(nav, **config) -> Atlas:
    store = AtlasStore("sqlite://")
    store.create_all()
    return Atlas(AtlasConfig(db_url="sqlite://", **config), navigator=nav, store=store)


def step(run: Run, obs: Observation) -> Action:
    """next_step, executed with success when there is something to execute."""
    action = run.next_step(obs)
    if action.type not in ("done", "failed", "need_variable"):
        run.report(Outcome(ok=True))
    return action


OTHER = screen(
    node("EditText", "field", "x", click=True, b=(0, 0, 500, 100)),
    node("Button", "z", "z", click=True, b=(0, 200, 500, 300)),
    node("Button", "y", "y", click=True, b=(0, 400, 500, 500)),
)
