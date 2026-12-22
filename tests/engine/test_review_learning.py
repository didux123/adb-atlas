"""Review I1-I4: effects seen, screens that keep loading, overlays, drift."""

from dumps import OTHER, PKG, index, new_atlas, node, screen, step, tapped
from helpers import ai_tap, resp

from adb_atlas.contract import Observation
from adb_atlas.engine.observe import MAX_LOADING_WAITS, MAX_UNREADABLE_WAITS
from adb_atlas.screen.fingerprint import Fingerprint
from adb_atlas.testing import FakeNavigator

# ---- I1: an effect visible only in the target's own label ----------------------------


def profile(label, locale="en-US"):
    return screen(
        node(text="Alice", rid="name", b=(0, 0, 500, 100)),
        node("Button", "follow", label, click=True, b=(0, 100, 200, 200)),
        node("Button", "msg", "Message", click=True, b=(300, 100, 500, 200)),
        node("Button", "more", "More", click=True, b=(600, 100, 800, 200)),
        locale=locale,
    )


FOLLOWING = ("Following", "Abonné")


def follow_brain(req):
    if any(f'text="{f}"' in e for e in req.elements for f in FOLLOWING):
        return resp("Profile", goal_reached=True)
    return resp("Profile", [ai_tap(1)], goal_reached=True)


def test_label_change_counts_as_an_effect_and_is_learned():
    nav = FakeNavigator(follow_brain)
    atlas = new_atlas(nav)
    for i in range(3):
        run = atlas.start_run("d", "Follow Alice", {})
        before = len(nav.requests)
        assert tapped(profile("Follow"), step(run, profile("Follow"))) == "Follow"
        assert step(run, profile("Following")).type == "done"
        assert len(nav.requests) - before == (2 if i == 0 else 0)
    policy = atlas.store.screen_detail(1)["policies"][0]
    assert policy["failure"] == 0 and policy["success"] == 3


def test_a_toggle_already_done_is_never_tapped_again_in_any_language():
    for locale in ("en-US", "fr-FR", None):
        nav = FakeNavigator(follow_brain)
        atlas = new_atlas(nav)
        run = atlas.start_run("d", "Follow Alice", {})
        step(run, profile("Follow"))
        assert step(run, profile("Following")).type == "done"
        label = "Abonné" if locale == "fr-FR" else "Following"
        again = atlas.start_run("d", "Follow Alice", {})
        assert again.next_step(profile(label, locale)).type == "done"


def test_label_shown_inside_the_touched_element():
    def compose(label):
        inner = node(text=label, b=(10, 110, 190, 190))
        return screen(
            node("View", click=True, b=(0, 100, 200, 200), kids=inner),
            node("Button", "msg", "Message", click=True, b=(300, 100, 500, 200)),
            node("Button", "more", "More", click=True, b=(600, 100, 800, 200)),
        )

    def brain(req):
        if any('text="Following"' in e for e in req.elements):
            return resp("Profile", goal_reached=True)
        return resp("Profile", [ai_tap(0)], goal_reached=True)

    nav = FakeNavigator(brain)
    atlas = new_atlas(nav)
    for asked in (2, 0):
        before = len(nav.requests)
        run = atlas.start_run("d", "Follow", {})
        assert step(run, compose("Follow")).type == "tap"
        assert step(run, compose("Following")).type == "done"
        assert len(nav.requests) - before == asked
    already = atlas.start_run("d", "Follow", {})
    assert already.next_step(compose("Following")).type == "done"


def test_same_label_is_still_a_failure():
    nav = FakeNavigator(follow_brain)
    run = new_atlas(nav).start_run("d", "Follow Alice", {})
    step(run, profile("Follow"))
    step(run, profile("Follow"))
    assert nav.requests[-1].hint == "screen unchanged"


# ---- I2: a screen that always looks loading, a dump that never shows the app ---------


PROGRESS = screen(
    node("ProgressBar", "prog", b=(0, 0, 1080, 20)),
    node(text="Step 2 of 5", b=(0, 100, 1080, 200)),
    node("Button", "next", "Continue", click=True, b=(0, 2000, 1080, 2100)),
)


def test_permanent_progress_bar_ends_up_asked_then_learned():
    def brain(req):
        if any("Step 2" in e for e in req.elements):
            return resp("Step", [ai_tap(2)])
        return resp("End", goal_reached=True)

    nav = FakeNavigator(brain)
    atlas = new_atlas(nav)
    for asked in (2, 0):
        before = len(nav.requests)
        run = atlas.start_run("d", "Sign up", {})
        for _ in range(MAX_LOADING_WAITS):
            assert run.next_step(PROGRESS).type == "wait"
        assert tapped(PROGRESS, step(run, PROGRESS)) == "Continue"
        # the next loading screen gets the same patience
        assert run.next_step(PROGRESS).type == "wait"
        assert step(run, OTHER).type == "done"
        assert len(nav.requests) - before == asked


def test_short_loading_never_asks():
    nav = FakeNavigator([resp("End", goal_reached=True)])
    run = new_atlas(nav).start_run("d", "G", {})
    for _ in range(MAX_LOADING_WAITS):
        run.next_step(PROGRESS)
    assert run.next_step(OTHER).type == "done" and len(nav.requests) == 1


def test_unreadable_screen_fails_with_a_reason():
    systemui = '<hierarchy><node class="V" package="com.android.systemui"/></hierarchy>'
    locked = Observation(ui_dump=systemui, package=PKG, screen_size=(1080, 2400))
    run = new_atlas(FakeNavigator([])).start_run("d", "G", {})
    for _ in range(MAX_UNREADABLE_WAITS):
        assert run.next_step(locked).type == "wait"
    last = run.next_step(locked)
    assert last.type == "failed" and "locked" in last.reason


# ---- I3: an overlay on a big known screen --------------------------------------------


BASE = [
    node("Button", f"b{i}", f"B{i}", click=True, b=(0, i * 50, 500, i * 50 + 50))
    for i in range(24)
]
MAIN = screen(*BASE)
SHEET = node(
    "FrameLayout", "sheet", b=(0, 300, 1080, 900),
    kids=node("Button", "buy", "Subscribe now", click=True, b=(100, 340, 900, 460))
    + node("Button", "close", "Close", click=True, b=(900, 300, 1000, 340)),
)  # fmt: skip
OVERLAID = screen(*BASE, SHEET)


def overlay_brain(obstacle):
    def brain(req):
        if any("Subscribe" in e for e in req.elements):
            tap = ai_tap(index(OVERLAID, text="Close"))
            return resp("Offer", [tap], is_obstacle=obstacle)
        if any('id="b7"' in e for e in req.elements):
            return resp("Main", [ai_tap(index(MAIN, text="B7"))])
        return resp("Other", goal_reached=True)

    return brain


def test_overlay_is_another_screen_and_the_good_recipe_survives():
    nav = FakeNavigator(overlay_brain(True))
    atlas = new_atlas(nav)
    run = atlas.start_run("d", "G", {})
    step(run, MAIN)
    assert step(run, OTHER).type == "done"
    for asked in (1, 0):  # the popup is learned once
        before = len(nav.requests)
        run = atlas.start_run("d", "G", {})
        assert tapped(OVERLAID, step(run, OVERLAID)) == "Close"
        back = step(run, MAIN)
        assert tapped(MAIN, back) == "B7" and back.source == "atlas"
        assert step(run, OTHER).type == "done"
        assert len(nav.requests) - before == asked


def test_added_element_covering_nothing_is_the_same_screen():
    extra = node("Button", "tip", "Tip", click=True, b=(600, 0, 900, 50))
    nav = FakeNavigator(overlay_brain(True))
    atlas = new_atlas(nav)
    run = atlas.start_run("d", "G", {})
    step(run, MAIN)
    step(run, OTHER)
    action = atlas.start_run("d", "G", {}).next_step(screen(*BASE, extra))
    assert action.source == "atlas"


def test_obstacle_answer_never_replaces_a_proven_recipe():
    nav = FakeNavigator(
        [
            resp("Main", [ai_tap(7)]),
            resp("Other", goal_reached=True),
            resp("Main", [ai_tap(3)], is_obstacle=True),
        ]
    )
    atlas = new_atlas(nav)
    for _ in range(2):
        run = atlas.start_run("d", "G", {})
        step(run, MAIN)
        step(run, OTHER)
    run = atlas.start_run("d", "G", {})
    step(run, MAIN)
    assert tapped(MAIN, step(run, MAIN)) == "B3"  # the tap did nothing: AI asked
    run.finish("aborted")
    again = atlas.start_run("d", "G", {}).next_step(MAIN)
    assert again.source == "atlas" and tapped(MAIN, again) == "B7"


# ---- I4: near matches must not drift away --------------------------------------------


def test_successive_small_changes_do_not_drift_to_another_screen():
    store = new_atlas(FakeNavigator([])).store
    paths = [f"p{i}" for i in range(20)]
    first = store.upsert_screen(
        Fingerprint("k0", frozenset(paths), False), PKG, None, name="A",
        description="", is_obstacle=False, thumbnail=None, elements=[], locale=None,
        app_version=None,
    )  # fmt: skip
    matched = []
    for i in range(1, 21):
        paths = [*paths[1:], f"q{i}"]
        fp = Fingerprint(f"k{i}", frozenset(paths), False)
        found = store.match_screen(fp, PKG, None, 0.85)
        matched.append(found is not None and found.id == first.id)
    assert matched[0] and not matched[-1]
