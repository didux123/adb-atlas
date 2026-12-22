"""An answer learned on a popup is given again only to the same question. Seen on a
real phone: "OK" learned on a welcome message confirmed "Delete all your orders?"."""

import pytest
from dumps import index, new_atlas, node, screen, step, tapped
from helpers import ai_tap, resp

from adb_atlas.testing import FakeNavigator

WELCOME = "Welcome to the shop!"
DELETE = "Delete all your orders? This cannot be undone."


def small(message, *labels, locale="en-US"):
    """A dialog in its own window."""
    buttons = "".join(
        node("Button", f"android:id/button{i + 1}", label, click=True,
             b=(100 + i * 400, 1200, 450 + i * 400, 1300))
        for i, label in enumerate(labels)
    )  # fmt: skip
    text = node("TextView", "android:id/message", message, b=(100, 1000, 900, 1150))
    return screen(
        node("FrameLayout", b=(80, 900, 1000, 1350), kids=text + buttons), locale=locale
    )


def modal(message, *labels, locale="en-US"):
    """A dialog drawn inside a full window, as Chrome does."""
    ids = ["positive_button", "negative_button"]
    buttons = "".join(
        node("Button", f"app:id/{ids[i]}", label, click=True,
             b=(100 + i * 400, 1200, 450 + i * 400, 1300))
        for i, label in enumerate(labels)
    )  # fmt: skip
    text = node(
        "TextView", "app:id/message_paragraph", message, b=(100, 1000, 900, 1150)
    )
    return screen(
        node("Button", "app:id/menu", "Menu", click=True, b=(900, 0, 1080, 100)),
        node(
            "FrameLayout", "app:id/tab_modal_dialog_container", click=True,
            b=(0, 100, 1080, 2400), kids=text + buttons,
        ),
        locale=locale,
    )  # fmt: skip


def answering(label, **kw):
    """An AI that always taps this label."""

    def brain(req):
        line = next(e for e in req.elements if f'text="{label}"' in e)
        return resp("Popup", [ai_tap(int(line[1:].split()[0]))], **kw)

    return brain


def visit(atlas, obs, variables=None):
    run = atlas.start_run("d", "G", variables or {})
    action = step(run, obs)
    run.finish("aborted")
    return tapped(obs, action), action.source


@pytest.mark.parametrize("box", [small, modal])
@pytest.mark.parametrize("obstacle", [True, False])
def test_same_buttons_another_question_asks_the_ai(box, obstacle):
    nav = FakeNavigator(answering("OK", is_obstacle=obstacle))
    atlas = new_atlas(nav)
    welcome = box(WELCOME, "OK", "Cancel")
    assert visit(atlas, welcome) == ("OK", "ai")
    assert visit(atlas, welcome) == ("OK", "atlas")
    nav._responses = answering("Cancel", is_obstacle=obstacle)
    delete = box(DELETE, "OK", "Cancel")
    assert visit(atlas, delete) == ("Cancel", "ai")
    # both answers are known from now on, each to its own question
    assert visit(atlas, delete) == ("Cancel", "atlas")
    assert visit(atlas, welcome) == ("OK", "atlas")
    assert len(nav.requests) == 2


def test_digits_and_variables_do_not_make_another_question():
    nav = FakeNavigator(answering("OK", is_obstacle=False))
    atlas = new_atlas(nav)
    paul = small("Send 1 photo to Paul?", "OK", "Cancel")
    zoe = small("Send 3 photo to Zoe?", "OK", "Cancel")
    run = atlas.start_run("d", "Send it", {"who": "Paul"})
    step(run, paul)
    run.finish("aborted")
    run = atlas.start_run("d", "Send it", {"who": "Zoe"})
    assert step(run, zoe).source == "atlas"


def test_closing_by_an_icon_does_not_depend_on_the_message():
    def ad(message):
        close = node(
            "ImageView", "app:id/close", "", "Close", click=True, b=(850, 910, 950, 980)
        )
        text = node("TextView", "app:id/text", message, b=(100, 1000, 900, 1150))
        return screen(node("FrameLayout", b=(80, 900, 1000, 1350), kids=close + text))

    first, second = ad("Try our new lamp"), ad("Chairs are on sale")
    nav = FakeNavigator(
        lambda req: resp(
            "Ad", [ai_tap(index(first, content_desc="Close"))], is_obstacle=True
        )
    )
    atlas = new_atlas(nav)
    assert visit(atlas, first)[1] == "ai"
    assert visit(atlas, second) == ("Close", "atlas")


def test_the_message_is_never_stored_in_clear():
    atlas = new_atlas(FakeNavigator(answering("OK", is_obstacle=True)))
    visit(atlas, small("Your code is Bluebird", "OK", "Cancel"))
    policies = atlas.store.screen_detail(1)["policies"]
    assert "luebird" not in str(policies[0]["recipe"])


def test_answer_learned_before_this_rule_is_checked_once():
    nav = FakeNavigator(answering("OK", is_obstacle=False))
    atlas = new_atlas(nav)
    welcome = small(WELCOME, "OK", "Cancel")
    visit(atlas, welcome)
    policy = atlas.store.get_policy("G", 1)
    policy.recipe[0].selectors[0].question = None
    atlas.store.update_policy_recipe(policy.id, policy.recipe)
    assert visit(atlas, welcome)[1] == "ai"
    assert visit(atlas, welcome)[1] == "atlas"
