"""Task 22: `adjust` — Atlas sets a wheel / picker / stepper to a goal variable by
calibrating it itself (no AI in the loop), the caller only sees swipes / taps."""

import json
from itertools import pairwise

from fake_wheel import FakeWheel, driver, index, play
from helpers import ai_tap, resp
from sqlalchemy import select

from adb_atlas import Secret
from adb_atlas.ai.schema import AiAction
from adb_atlas.engine.discover import GOAL_CHECK_HINT
from adb_atlas.knowledge.models import Policy
from adb_atlas.testing import FakeNavigator

GOAL = "Créer un compte né le {birthday}"


def adjust(device: FakeWheel, part: str = "year", **kw) -> AiAction:
    wheel = index(device, "wheel")
    fields = {
        "control_index": wheel,
        "value_index": wheel,
        "target_template": "{birthday}",
        "part": part,
    }
    fields.update(kw)
    return AiAction(type="adjust", **fields)


def learn_answer(device: FakeWheel, action: AiAction | None = None):
    """The AI describes the wheel once, then taps Suivant."""
    return resp(
        "Date de naissance",
        actions=[action or adjust(device), ai_tap(index(device, "next"))],
        goal_reached=True,
    )


def welcome():
    return resp("Bienvenue", goal_reached=True)


def swipe_reasons(store, run) -> list[str]:
    return [
        s["action"]["reason"]
        for s in store.run_steps(run.id)
        if s["action"]["type"] in ("swipe", "tap") and "adjust" in s["action"]["reason"]
    ]


def stored_recipe(store) -> list[dict]:
    with store._sessions() as s:
        return next(row.recipe for row in s.scalars(select(Policy)))


# ---- numeric wheels ----------------------------------------------------------------


def test_year_wheel_minus_3_per_swipe_converges_with_fine_tuning(atlas_factory, store):
    device = FakeWheel(2008, coarse=[-3], fine=-1)
    nav = FakeNavigator([learn_answer(device), welcome()])
    run = atlas_factory(nav).start_run("d", GOAL, {"birthday": "15/03/1997"})
    actions = play(run, driver(device))
    assert actions[-1].type == "done"
    assert device.value == 1997
    assert ("tap", "next") in device.actions
    # 1 trial + 2 long swipes (2005→1999), then 2 short ones (calibrated, 1998→1997)
    assert device.swipes() == [
        ("swipe", "up", True),
        ("swipe", "up", True),
        ("swipe", "up", True),
        ("swipe", "up", False),
        ("swipe", "up", False),
    ]
    assert len(nav.requests) == 2  # the adjust answer, then the goal check
    assert nav.requests[1].hint == GOAL_CHECK_HINT
    reasons = swipe_reasons(store, run)
    assert len(reasons) == 5
    assert "adjust year 2008→1997: swipe 1/?" in reasons[0]
    assert all("adjust year 2008→1997: swipe" in r for r in reasons)
    # the caller only ever got plain swipes with the wheel's bounds and a direction
    swipes = [a for a in actions if a.type == "swipe"]
    assert all(a.direction == "up" and a.target.bounds for a in swipes)
    assert swipes[0].target.bounds == (100, 800, 980, 1400)
    assert swipes[-1].target.bounds == (100, 1040, 980, 1160)  # the centre item
    assert all(a.type != "adjust" for a in actions)


def test_wheel_plus_one_per_swipe(atlas_factory, store):
    device = FakeWheel(2008, coarse=[1], fine=1)
    nav = FakeNavigator([learn_answer(device), welcome()])
    run = atlas_factory(nav, max_steps=40).start_run(
        "d", GOAL, {"birthday": "1997-03-15"}
    )
    actions = play(run, driver(device))
    assert actions[-1].type == "done"
    swipes = device.swipes()
    assert swipes[0] == ("swipe", "up", True)  # trial: 2008 → 2009
    assert swipes[1:] == [("swipe", "down", True)] * 12  # 2009 → 1997
    assert len(nav.requests) == 2


def test_uneven_wheel_converges(atlas_factory, store):
    device = FakeWheel(2008, coarse=[-3, -2, -4], fine=-1)
    nav = FakeNavigator([learn_answer(device), welcome()])
    run = atlas_factory(nav).start_run("d", GOAL, {"birthday": "15.03.1997"})
    actions = play(run, driver(device))
    assert actions[-1].type == "done"
    assert ("tap", "next") in device.actions
    assert len(device.swipes()) <= 8


def test_inc_dec_buttons(atlas_factory, store):
    device = FakeWheel(3, mode="buttons")
    answer = resp(
        "Quantité",
        actions=[
            AiAction(
                type="adjust",
                value_index=index(device, "qty"),
                inc_index=index(device, "plus"),
                dec_index=index(device, "minus"),
                target_template="{quantity}",
            ),
            ai_tap(index(device, "next")),
        ],
        goal_reached=True,
    )
    nav = FakeNavigator([answer, welcome()])
    run = atlas_factory(nav).start_run("d", "Commander {quantity}", {"quantity": "7"})
    actions = play(run, driver(device))
    assert actions[-1].type == "done"
    assert device.actions == [("tap", "plus")] * 4 + [("tap", "next")]
    taps = [a for a in actions if a.type == "tap"]
    assert taps[0].target.bounds == (700, 1000, 900, 1200)
    assert "adjust value 3→7: tap 1/?" in taps[0].reason  # calibrating
    assert "adjust value 3→7: tap 2/4" in taps[1].reason


def test_value_not_changing_asks_the_ai(atlas_factory, store):
    device = FakeWheel(2008, coarse=[0], fine=0)
    give_up = resp("Date de naissance", impossible_reason="wheel stuck")
    nav = FakeNavigator([learn_answer(device), give_up])
    run = atlas_factory(nav).start_run("d", GOAL, {"birthday": "15/03/1997"})
    actions = play(run, driver(device))
    # one trial in each direction, then back to the AI with the hint
    assert device.swipes() == [("swipe", "up", True), ("swipe", "down", True)]
    assert nav.requests[1].hint == "adjust failed: value did not change"
    assert actions[-1].type == "failed"
    with store._sessions() as s:
        policy = s.scalars(select(Policy)).one()
    assert policy.consecutive_failures >= 1  # the existing failure rules


def test_oscillation_guard(atlas_factory, store):
    # every swipe, long or short, moves by 3: 1997 cannot be reached from 2008
    device = FakeWheel(2008, coarse=[-3], fine=-3)
    give_up = resp("Date de naissance", impossible_reason="cannot")
    nav = FakeNavigator([learn_answer(device), give_up])
    run = atlas_factory(nav).start_run("d", GOAL, {"birthday": "15/03/1997"})
    play(run, driver(device))
    assert "oscillates" in nav.requests[1].hint
    directions = [d for _, d, _ in device.swipes()]
    reversals = sum(a != b for a, b in pairwise(directions))
    assert reversals == 3
    assert len(device.swipes()) < 60


def test_max_steps_counts_every_served_swipe(atlas_factory, store):
    device = FakeWheel(2008, coarse=[-3], fine=-1)
    nav = FakeNavigator([learn_answer(device)])
    run = atlas_factory(nav, max_steps=3).start_run(
        "d", GOAL, {"birthday": "15/03/1997"}
    )
    actions = play(run, driver(device))
    assert [a.type for a in actions] == ["swipe", "swipe", "swipe", "failed"]
    assert actions[-1].reason == "max_steps"
    assert len(nav.requests) == 1


def test_replay_with_another_date_needs_no_ai(atlas_factory, store):
    first = FakeWheel(2008, coarse=[-3], fine=-1)
    nav = FakeNavigator([learn_answer(first), welcome()])
    run = atlas_factory(nav).start_run("d", GOAL, {"birthday": "15/03/1997"})
    assert play(run, driver(first))[-1].type == "done"
    # a new run, another date, a fresh wheel (back at 2008): the stored step
    again = FakeWheel(2008, coarse=[-3], fine=-1)
    nav2 = FakeNavigator([])
    run2 = atlas_factory(nav2).start_run("d", GOAL, {"birthday": "02/05/2013"})
    actions = play(run2, driver(again))
    assert actions[-1].type == "done" and actions[-1].source == "atlas"
    assert nav2.requests == []  # zero AI calls
    assert again.value == 2013
    assert ("tap", "next") in again.actions
    assert any("adjust year 2008→2013" in r for r in swipe_reasons(store, run2))


def test_replay_lacking_the_target_variable_asks_the_caller(atlas_factory, store):
    first = FakeWheel(2008, coarse=[-3], fine=-1)
    nav = FakeNavigator([learn_answer(first), welcome()])
    run = atlas_factory(nav).start_run("d", GOAL, {"birthday": "15/03/1997"})
    play(run, driver(first))
    run2 = atlas_factory(FakeNavigator([])).start_run("d", GOAL, {})
    drv = driver(FakeWheel(2008, coarse=[-3], fine=-1))
    actions = play(run2, drv)
    assert actions[-1].type == "need_variable"
    assert actions[-1].missing.name == "birthday"
    run2.provide({"birthday": "01/01/2007"})
    assert play(run2, drv)[-1].type == "done"


# ---- text wheels (display) -----------------------------------------------------------


def test_month_wheel_with_display_not_stored_and_asked_again(atlas_factory, store):
    device = FakeWheel("Mar", mode="months")
    answer = learn_answer(device, adjust(device, part="month", display="Oct"))
    nav = FakeNavigator([answer, welcome()])
    run = atlas_factory(nav).start_run("d", GOAL, {"birthday": "15/10/1997"})
    actions = play(run, driver(device))
    assert actions[-1].type == "done"
    assert device.screen == "done"
    assert len(device.swipes()) == 7  # Mar → Oct, one item per swipe
    assert all(not long for _, _, long in device.swipes())  # the centre item only
    recipe = stored_recipe(store)
    assert recipe[0]["type"] == "adjust"
    assert "display" not in json.dumps(recipe) and "Oct" not in json.dumps(recipe)
    # a new run (another date): display asked once, with the hint, then no AI
    again = FakeWheel("Mar", mode="months")
    display = learn_answer(again, adjust(again, part="month", display="Dec"))
    nav2 = FakeNavigator([display])
    run2 = atlas_factory(nav2).start_run("d", GOAL, {"birthday": "1997-12-01"})
    actions = play(run2, driver(again))
    assert actions[-1].type == "done"
    assert [r.hint for r in nav2.requests] == [
        "adjust display for {birthday} part month"
    ]
    assert again.screen == "done"
    assert len(store.ai_calls(run2.id)) == 1  # logged as usual


def test_display_missing_on_replay_hands_back_to_the_ai(atlas_factory, store):
    device = FakeWheel("Mar", mode="months")
    answer = learn_answer(device, adjust(device, part="month", display="Oct"))
    play(
        atlas_factory(FakeNavigator([answer, welcome()])).start_run(
            "d", GOAL, {"birthday": "15/10/1997"}
        ),
        driver(device),
    )
    again = FakeWheel("Mar", mode="months")
    no_display = resp("Date de naissance", actions=[ai_tap(index(again, "next"))])
    stop = resp("Date de naissance", impossible_reason="stop")
    nav2 = FakeNavigator([no_display, no_display, stop])
    run2 = atlas_factory(nav2).start_run("d", GOAL, {"birthday": "1997-12-01"})
    play(run2, driver(again))
    assert nav2.requests[0].hint == "adjust display for {birthday} part month"
    assert "adjust display" in nav2.requests[1].hint  # one retry
    assert nav2.requests[2].hint.startswith("adjust failed: no display")


# ---- validation ------------------------------------------------------------------------


def test_secret_target_is_an_invalid_answer(atlas_factory, store):
    device = FakeWheel(2008)
    stop = resp("Date de naissance", impossible_reason="stop")
    nav = FakeNavigator([learn_answer(device), stop])
    run = atlas_factory(nav).start_run("d", GOAL, {"birthday": Secret("15/03/1997")})
    play(run, driver(device))
    assert "must not reference a secret" in nav.requests[1].hint
    assert device.swipes() == []
    rows = json.dumps(store.run_steps(run.id))
    assert "1997" not in rows


def test_literal_or_unknown_target_is_invalid(atlas_factory, store):
    device = FakeWheel(2008)
    literal = learn_answer(device, adjust(device, target_template="1997"))
    stop = resp("Date de naissance", impossible_reason="stop")
    nav = FakeNavigator([literal, stop])
    run = atlas_factory(nav).start_run("d", GOAL, {"birthday": "15/03/1997"})
    play(run, driver(device))
    assert "must reference a goal variable" in nav.requests[1].hint


def test_editable_value_node_is_invalid(atlas_factory, store):
    from helpers import idx_of, obs

    edit = idx_of("conversation_empty.xml", rid="compose_message_text")
    bad = resp(
        "Écran",
        actions=[
            AiAction(
                type="adjust",
                control_index=edit,
                value_index=edit,
                target_template="{birthday}",
            )
        ],
    )
    stop = resp("Écran", impossible_reason="stop")
    nav = FakeNavigator([bad, stop])
    run = atlas_factory(nav).start_run("d", GOAL, {"birthday": "15/03/1997"})
    run.next_step(obs("conversation_empty.xml"))
    assert "non-editable" in nav.requests[1].hint


def test_adjusted_variable_is_never_detected_as_the_instance(atlas_factory, store):
    # the stepper already shows the target: done at once, then Suivant; the
    # value node showing {quantity} must not become an instance node (a replay
    # with another quantity would then never run)
    device = FakeWheel(3, mode="buttons")
    answer = resp(
        "Quantité",
        actions=[
            AiAction(
                type="adjust",
                value_index=index(device, "qty"),
                inc_index=index(device, "plus"),
                dec_index=index(device, "minus"),
                target_template="{quantity}",
            ),
            ai_tap(index(device, "next")),
        ],
        goal_reached=True,
    )
    goal = "Commander {quantity}"
    nav = FakeNavigator([answer, welcome()])
    run = atlas_factory(nav).start_run("d", goal, {"quantity": "3"})
    assert play(run, driver(device))[-1].type == "done"
    assert device.actions == [("tap", "next")]
    again = FakeWheel(3, mode="buttons")
    nav2 = FakeNavigator([])
    run2 = atlas_factory(nav2).start_run("d", goal, {"quantity": "5"})
    assert play(run2, driver(again))[-1].type == "done"
    assert nav2.requests == []
    assert again.actions == [("tap", "plus")] * 2 + [("tap", "next")]


# ---- the recipe goes on after the adjust ---------------------------------------------


def test_adjust_alone_then_the_ai_is_asked_what_next(atlas_factory, store):
    from adb_atlas.engine.discover import EXTEND_HINT

    device = FakeWheel(2008, coarse=[-3], fine=-1)
    only = resp("Date de naissance", actions=[adjust(device)])
    nxt = resp("Date de naissance", actions=[ai_tap(index(device, "next"))])
    nav = FakeNavigator([only, nxt, welcome()])
    run = atlas_factory(nav).start_run("d", GOAL, {"birthday": "15/03/1997"})
    actions = play(run, driver(device))
    assert actions[-1].type == "done"
    assert device.value == 1997 and ("tap", "next") in device.actions
    assert nav.requests[1].hint == EXTEND_HINT  # continues, never stops there
    assert any("adjust {birthday} year 2008→1997 reached" in h
               for h in nav.requests[1].history)  # fmt: skip


def test_ai_repeating_an_adjust_already_done_ends_the_run(atlas_factory, store):
    device = FakeWheel(1997)
    nav = FakeNavigator(lambda req: resp("Date de naissance", actions=[adjust(device)]))
    run = atlas_factory(nav).start_run("d", GOAL, {"birthday": "15/03/1997"})
    actions = play(run, driver(device))
    assert actions[-1].type == "failed"
    assert actions[-1].reason == "adjust: no progress"
    from adb_atlas.engine.adjusting import MAX_IDLE_ADJUSTS

    assert len(nav.requests) == MAX_IDLE_ADJUSTS + 1  # bounded, never recursing
    assert device.swipes() == []


def test_prompt_explains_adjust():
    from adb_atlas.ai.prompt import system_prompt

    text = system_prompt()
    assert '"adjust"' in text and "never emit a series of swipes" in text
    assert "adjust display for {variable} part P" in text


def test_target_without_the_part_hands_back(atlas_factory, store):
    device = FakeWheel(2008)
    stop = resp("Date de naissance", impossible_reason="stop")
    nav = FakeNavigator([learn_answer(device), stop])
    run = atlas_factory(nav).start_run("d", GOAL, {"birthday": "le quinze mars"})
    play(run, driver(device))
    assert nav.requests[1].hint.startswith("adjust failed: no year in {birthday}")
    assert device.swipes() == []


def test_several_adjusts_already_set_go_on(atlas_factory, store):
    # four controls already showing their targets: no action, no false "no progress"
    device = FakeWheel(1997)
    answer = resp(
        "Date de naissance",
        actions=[adjust(device) for _ in range(4)] + [ai_tap(index(device, "next"))],
        goal_reached=True,
    )
    nav = FakeNavigator([answer, welcome()])
    run = atlas_factory(nav).start_run("d", GOAL, {"birthday": "15/03/1997"})
    actions = play(run, driver(device))
    assert [a.type for a in actions] == ["tap", "done"]


def test_repair_merge_takes_the_new_adjust_nodes():
    # "selector not found" on an adjust step: the AI's new description replaces
    # the old nodes when its answer is merged into the stored recipe
    from adb_atlas.contract import Selector
    from adb_atlas.engine import serve
    from adb_atlas.recipe import AdjustSpec, NodeRef, RecipeStep

    def step(rid):
        ref = NodeRef(selector=Selector(resource_id=rid))
        spec = AdjustSpec(target_template="{birthday}", value=ref, control=ref)
        return RecipeStep(type="adjust", adjust=spec)

    tap = RecipeStep(type="tap", selectors=[Selector(resource_id="next")])
    old, new = [step("old"), tap], [step("new"), tap]
    assert serve.merge_offset(old, new, {1: (None, tap.selectors[0])}, 0) == 0
    merged = serve.merge_selectors(old, new, 0)
    assert merged[0].adjust.control.selector.resource_id == "new"
    assert old[0].adjust.control.selector.resource_id == "old"  # a copy
