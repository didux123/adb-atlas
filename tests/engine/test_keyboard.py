"""The keyboard is not part of the page, an empty password field is not a filled one,
and a repaired last step does not reach the goal. Seen with the lab app."""

from dumps import index, new_atlas, node, screen, step
from helpers import ai_tap, resp

from adb_atlas.screen.parse import compact_elements, parse_dump
from adb_atlas.testing import FakeNavigator

IME = "com.google.android.inputmethod.latin"


def keyboard(action="Next"):
    keys = "".join(
        node("FrameLayout", f"key_{i}", desc=c, click=True,
             b=(i * 100, 1600, i * 100 + 100, 1700))
        for i, c in enumerate("qwertyuio")
    ) + node("FrameLayout", "ime_action", desc=action, click=True, b=(900, 2100, 1080, 2200))  # fmt: skip
    return node("FrameLayout", b=(0, 1500, 1080, 2200), kids=keys).replace(
        'package="com.ex.app"', f'package="{IME}"'
    )


def page(title, *buttons, keys=""):
    """Android lists the keyboard before the app."""
    inside = node(rid=f"title_{title}", text=title, b=(0, 0, 1080, 90)) + "".join(
        node("Button", b.lower(), b, click=True, b=(0, 200 + i * 200, 500, 300 + i * 200))
        for i, b in enumerate(buttons)
    )  # fmt: skip
    return screen(keys + node("FrameLayout", b=(0, 0, 1080, 2400), kids=inside))


def test_two_pages_are_told_apart_when_the_keyboard_is_open():
    chat = page("Chat", "Send", keys=keyboard())
    form = page("Form", "Create", keys=keyboard())
    nav = FakeNavigator(
        lambda req: (
            resp("Page", [ai_tap(index(chat, text="Send"))])
            if any("Send" in e for e in req.elements)
            else resp("Page", [ai_tap(index(form, text="Create"))])
        )
    )
    atlas = new_atlas(nav)
    run = atlas.start_run("d", "Finish", {})
    first = step(run, chat)
    other = atlas.start_run("d", "Finish", {}).next_step(form)
    assert first.screen_id != other.screen_id and other.source == "ai"


def test_opening_the_keyboard_keeps_the_recipe():
    closed = page("Form", "One", "Two", "Three")
    opened = page("Form", "One", "Two", "Three", keys=keyboard())
    nav = FakeNavigator(
        lambda req: resp(
            "Form",
            [ai_tap(index(closed, text=t)) for t in ("One", "Two", "Three")],
            goal_reached=True,
        )
    )
    run = new_atlas(nav).start_run("d", "Finish", {})
    actions = [step(run, closed), step(run, opened), step(run, closed)]
    assert [a.target.bounds[1] for a in actions] == [200, 400, 600]
    assert len(nav.requests) == 1


def test_the_ai_sees_the_action_key_but_not_the_letters():
    root = parse_dump(page("Form", "One", keys=keyboard("Search")).ui_dump)
    shown = "\n".join(compact_elements(root))
    assert 'desc="Search"' in shown and 'desc="q"' not in shown and "One" in shown


def test_an_empty_password_field_shows_its_hint():
    def shown(text):
        field = node(
            "EditText", "pw", text, click=True, password="true", hint="Password"
        )
        return compact_elements(parse_dump(screen(field).ui_dump))[0]

    assert 'text="Password"' in shown("Password")
    assert 'text="•••"' in shown("••••••") and "hunter2" not in shown("hunter2")


def test_a_repaired_last_step_does_not_reach_the_goal():
    """The tour got one page longer: its new "Next" replaces "Start" for this run."""

    def tour(title, label):
        return screen(
            node(rid="title", text=title, b=(0, 0, 1080, 90)),
            node("Button", "next", label, click=True, b=(0, 200, 500, 300)),
            node("Button", "buy", "Buy", click=True, b=(0, 400, 500, 500)),
            node("Button", "help", "Help", click=True, b=(0, 600, 500, 700)),
        )

    home = tour("Ready", "Refresh")
    short = [tour("Lists", "Next"), tour("Share", "Start")]
    long = [tour("Lists", "Next"), tour("Share", "Next"), tour("Sync", "Start")]
    nav = FakeNavigator(
        lambda req: (
            resp("Tour", goal_reached=True)
            if any('text="Ready"' in e for e in req.elements)
            else resp("Tour", [ai_tap(1)])
        )
    )
    atlas = new_atlas(nav)
    for pages in (short, short, long, long, short):
        run = atlas.start_run("d", "Finish the tour", {})
        assert [step(run, p).type for p in pages] == ["tap"] * len(pages)
        assert step(run, home).type == "done"
