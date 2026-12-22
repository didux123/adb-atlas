"""Review B1/I5: which element a learned step touches when its label changed."""

import pytest
from dumps import OTHER, index, new_atlas, node, screen, step, tapped
from helpers import ai_tap, resp

from adb_atlas.testing import FakeNavigator


def dialog(text, ok, no, locale, prefix="android:id/", b=(100, 800, 980, 1400)):
    inner = (
        node(text=text, rid=f"{prefix}message", b=(100, 800, 980, 1100))
        + node("Button", f"{prefix}button2", no, click=True, b=(100, 1200, 400, 1300))
        + node("Button", f"{prefix}button1", ok, click=True, b=(600, 1200, 900, 1300))
        + node("CheckBox", "cb", "x", click=True, b=(100, 1120, 200, 1180))
    )
    return screen(node("FrameLayout", b=b, kids=inner), locale=locale)


LOCALES = [("en-US", "en-US"), (None, None), ("en-US", "fr-FR"), ("en-US", None)]


@pytest.mark.parametrize(("first", "second"), LOCALES)
@pytest.mark.parametrize("prefix", ["android:id/", "com.ex.app:id/"])
def test_obstacle_recipe_never_taps_another_label(first, second, prefix):
    tips = dialog("Enable tips?", "OK", "No", first, prefix)
    delete = dialog("Delete all your photos?", "DELETE", "CANCEL", second, prefix)

    def brain(req):
        if any("Delete all" in e for e in req.elements):
            return resp("Delete", [ai_tap(index(delete, text="CANCEL"))])
        return resp("Tips", [ai_tap(index(tips, text="OK"))], is_obstacle=True)

    nav = FakeNavigator(brain)
    atlas = new_atlas(nav)
    run = atlas.start_run("d", "A", {})
    step(run, tips)
    run.finish("aborted")
    asked = len(nav.requests)

    same = atlas.start_run("d", "B", {})  # the very same popup: no AI
    assert tapped(tips, same.next_step(tips)) == "OK"
    assert len(nav.requests) == asked

    action = atlas.start_run("d", "C", {}).next_step(delete)
    assert tapped(delete, action) == "CANCEL"
    assert len(nav.requests) == asked + 1


@pytest.mark.parametrize("prefix", ["android:id/", "com.ex.app:id/"])
def test_goal_recipe_on_a_dialog_compares_labels(prefix):
    keep = dialog("Keep it?", "KEEP", "No", None, prefix)
    delete = dialog("Delete it?", "DELETE", "CANCEL", None, prefix)
    nav = FakeNavigator(
        [
            resp("Dialog", [ai_tap(index(keep, text="KEEP"))]),
            resp("Dialog", [ai_tap(index(delete, text="CANCEL"))]),
        ]
    )
    atlas = new_atlas(nav)
    run = atlas.start_run("d", "A", {})
    step(run, keep)
    run.finish("aborted")
    action = atlas.start_run("d", "A", {}).next_step(delete)
    assert tapped(delete, action) == "CANCEL" and len(nav.requests) == 2


def test_app_element_still_replays_in_another_language():
    def home(label, locale):
        return screen(
            node(
                "FrameLayout",
                b=(0, 0, 1080, 2400),
                kids=node("Button", "com.ex.app:id/go", label, click=True)
                + node("Button", "com.ex.app:id/b", "b", click=True)
                + node("Button", "com.ex.app:id/c", "c", click=True),
            ),
            locale=locale,
        )

    nav = FakeNavigator([resp("Home", [ai_tap(1)])])
    atlas = new_atlas(nav)
    run = atlas.start_run("d", "G", {})
    step(run, home("Start", "en-US"))
    run.finish("aborted")
    action = atlas.start_run("d", "G", {}).next_step(home("Démarrer", "fr-FR"))
    assert action.source == "atlas" and action.type == "tap"


def test_framework_id_on_a_full_screen_replays_in_another_language():
    def settings(labels, locale):
        rows = "".join(
            node("TextView", "android:id/title", label, click=True,
                 b=(0, i * 200, 1080, i * 200 + 150))
            for i, label in enumerate(labels)
        )  # fmt: skip
        return screen(
            node("FrameLayout", b=(0, 0, 1080, 2400), kids=rows), locale=locale
        )

    nav = FakeNavigator([resp("Settings", [ai_tap(3)])])
    atlas = new_atlas(nav)
    run = atlas.start_run("d", "G", {})
    step(run, settings(["Wi-Fi", "Display", "Sound"], "en-US"))
    run.finish("aborted")
    french = settings(["Wi-Fi", "Affichage", "Son"], "fr-FR")
    action = atlas.start_run("d", "G", {}).next_step(french)
    assert action.source == "atlas" and tapped(french, action) == "Son"


def picker(first):
    photo = node(
        "ImageView", "icon_thumbnail", desc=first, click=True, b=(0, 200, 300, 500)
    ) + node(
        "ImageView",
        "icon_thumbnail",
        desc="Photo taken on Jan 1, 2020",
        click=True,
        b=(300, 200, 600, 500),
    )
    return screen(
        node("GridView", "grid", scrollable="true", b=(0, 200, 1080, 2400), kids=photo),
        node("Button", "cancel", "Cancel", click=True, b=(0, 0, 200, 100)),
        node("Button", "albums", "Albums", click=True, b=(500, 0, 700, 100)),
    )


def run_picker(positional, times=4):
    def brain(req):
        if any("icon_thumbnail" in e for e in req.elements):
            return resp("Picker", [ai_tap(1, positional=positional)])
        return resp("End", goal_reached=True)

    nav = FakeNavigator(brain)
    atlas = new_atlas(nav)
    calls = []
    for i in range(times):
        before = len(nav.requests)
        run = atlas.start_run("d", "Post the photo", {})
        obs = picker(f"Photo taken on Dec {i + 1}, 2026")
        assert tapped(obs, step(run, obs)) == f"Photo taken on Dec {i + 1}, 2026"
        assert step(run, OTHER).type == "done"
        calls.append(len(nav.requests) - before)
    policies = atlas.store.screen_detail(1)["policies"]
    active = [p for p in policies if p["active"]]
    return calls, [len(p["recipe"][0]["selectors"]) for p in active]


def test_positional_target_replays_whatever_its_label():
    calls, selectors = run_picker(True)
    assert calls[1:] == [0, 0, 0] and selectors == [1]


def test_stored_selectors_are_capped_per_language():
    _, selectors = run_picker(False, times=6)
    assert selectors == [3]


def test_positional_is_ignored_when_the_label_names_a_variable():
    def chats(first):
        rows = node("TextView", "row", first, click=True, b=(0, 200, 1080, 300)) + node(
            "TextView", "row", "Zoe", click=True, b=(0, 300, 1080, 400)
        )
        return screen(
            node(
                "ListView", "list", scrollable="true", b=(0, 200, 1080, 2400), kids=rows
            ),
            node("Button", "new", "New", click=True, b=(0, 0, 200, 100)),
        )

    nav = FakeNavigator(
        [resp("Chats", [ai_tap(1, positional=True)]), resp("Chats", [ai_tap(3)])]
    )
    atlas = new_atlas(nav)
    run = atlas.start_run("d", "Write to {contact}", {"contact": "Paul"})
    step(run, chats("Paul"))
    run.finish("aborted")
    action = atlas.start_run("d", "Write to {contact}", {"contact": "Marie"}).next_step(
        chats("Paul")
    )
    assert action.source == "ai"
