"""Instance check (tasks 15/16): is the variable instance a screen is specific to
shown? Token-boundary matching on the instance node, else on non-editable nodes
outside scrollable containers; automatic detection only when unambiguous."""

from pathlib import Path

import pytest

from adb_atlas import File, Secret
from adb_atlas.contract import Selector
from adb_atlas.instance import (
    InstanceNode,
    detect_instance_nodes,
    instance_shown,
    invalid_templates,
    merge_nodes,
    mismatch_hint,
    tokens,
    value_shown_in,
    verifiable,
)
from adb_atlas.screen.parse import iter_nodes, parse_dump
from adb_atlas.screen.selector import build_selector

FIXTURES = Path(__file__).parent / "fixtures" / "dumps"
EMPTY = (FIXTURES / "conversation_empty.xml").read_text(encoding="utf-8")
FILLED = (FIXTURES / "conversation_filled.xml").read_text(encoding="utf-8")
LIST = (FIXTURES / "messages_list_3.xml").read_text(encoding="utf-8")
BUBBLE = 'text="On se voit demain ?"'


def header(xml: str, title: str):
    return parse_dump(xml.replace('text="Paul"', f'text="{title}"', 1))


def node(root, rid: str):
    return next(n for n in iter_nodes(root) if n.resource_id.endswith(rid))


def title_ref(root, template="{contact}", variables=None) -> InstanceNode:
    sel = build_selector(node(root, "conversation_title"), variables or {}, "fr-FR")
    return InstanceNode.from_node(template, sel)


# ---- normalisation / token rule ---------------------------------------------------


def test_tokens_casefold_strip_diacritics_and_punctuation():
    assert tokens("  Jean-Pierre O'Neil ! ") == ["jean", "pierre", "o", "neil"]
    assert tokens("ÉLODIE Léa") == ["elodie", "lea"]
    assert tokens("06.12.34.56.78") == ["06", "12", "34", "56", "78"]


@pytest.mark.parametrize(
    "shown, value",
    [
        ("06 12 34 56 78", "0612345678"),
        ("0612345678", "06 12 34 56 78"),
        ("06.12.34.56.78", "+33 6 12 34 56 78"),
        ("+33 6 12 34 56 78", "0612345678"),
        ("Appel de 06 12 34 56 78", "0612345678"),
        ("Paul", "paul"),
        ("Léa", "Lea"),
        ("Lea", "Léa"),
        ("Jean-Pierre", "jean pierre"),
        ("Conversation avec Marie Curie", "Marie Curie"),
        ("Bob D.", "bob d"),
    ],
)
def test_value_shown_with_formatting_differences(shown, value):
    assert value_shown_in(value, shown)


@pytest.mark.parametrize(
    "shown, value",
    [
        ("06 00 00 00 00", "0612345678"),
        ("06 00 00 00 00", "+33 6 12 34 56 78"),
        ("Marie", "Paul"),
        ("Salut", "Sal"),  # inside a word: not a token run
        ("Paulette", "Paul"),
        ("Marie Paul", "Paul Marie"),  # order matters
        ("1234567", "123456"),  # short digit values need full equality
    ],
)
def test_value_not_shown(shown, value):
    assert not value_shown_in(value, shown)


@pytest.mark.parametrize(
    "value, ok",
    [
        ("Al", False),
        ("Léa", True),
        ("Bo", False),
        ("42", False),
        ("12345", False),
        ("123456", True),
        ("06 12 34 56 78", True),
        (" !! ", False),
        ("A1", False),
    ],
)
def test_verifiable_thresholds(value, ok):
    assert verifiable(value) is ok


def test_al_is_never_matched_in_salut():
    root = header(EMPTY, "Salut Al")
    assert not instance_shown(["{contact}"], {"contact": "Al"}, root)


# ---- whole-screen fallback (no instance node known) -------------------------------


def test_fallback_ignores_history_bubbles_in_scrollable_lists():
    """A bubble mentioning the target does not prove the conversation."""
    root = parse_dump(EMPTY.replace(BUBBLE, 'text="Appelle 06 12 34 56 78 stp"'))
    assert not instance_shown(["{contact}"], {"contact": "0612345678"}, root)
    root = parse_dump(EMPTY.replace(BUBBLE, 'text="Tu as vu Julien ?"'))
    assert not instance_shown(["{contact}"], {"contact": "Julien"}, root)


def test_fallback_content_desc_counts_status_bar_and_typed_text_do_not():
    root = parse_dump(EMPTY.replace('content-desc="Retour"', 'content-desc="Julien"'))
    assert instance_shown(["{contact}"], {"contact": "Julien"}, root)
    assert not instance_shown(["{t}"], {"t": "120000"}, header(EMPTY, "Marie"))
    # "Bonjour Paul" is typed in the editable field; the header shows Marie
    assert not instance_shown(["{c}"], {"c": "Paul"}, header(FILLED, "Marie"))


def test_secret_never_shown_and_file_by_name():
    root = header(EMPTY, "0612345678")
    assert not instance_shown(["{contact}"], {"contact": Secret("0612345678")}, root)
    root = header(EMPTY, "plage.jpg")
    assert instance_shown(["{photo}"], {"photo": File(path="/tmp/x/plage.jpg")}, root)


def test_missing_or_unverifiable_value_is_not_shown():
    root = header(EMPTY, "Paul")
    assert not instance_shown(["{contact}"], {}, root)
    assert not instance_shown(["{contact}"], {"contact": " !! "}, root)


def test_every_template_must_be_shown():
    root = header(EMPTY, "Paul")
    variables = {"contact": "Paul", "other": "Zoé"}
    assert instance_shown(["{contact}"], variables, root)
    assert not instance_shown(["{contact}", "{other}"], variables, root)
    assert instance_shown([], variables, root)  # generic screen


# ---- instance node ----------------------------------------------------------------


def test_instance_node_compares_only_that_node():
    learned = header(EMPTY, "06 00 00 00 00")
    ref = title_ref(learned)
    # the target's number in a NON-scrollable node elsewhere does not count:
    # only the header (the instance node) is compared
    xml = EMPTY.replace('text="Paul"', 'text="06 00 00 00 00"', 1).replace(
        'content-desc="Retour"', 'content-desc="06 12 34 56 78"'
    )
    root = parse_dump(xml)
    assert not instance_shown([ref], {"contact": "0612345678"}, root)
    assert instance_shown([ref], {"contact": "0612345678"}, header(EMPTY, "0612345678"))


def test_instance_node_missing_on_screen_means_not_shown():
    ref = title_ref(header(EMPTY, "Paul"))
    root = parse_dump(EMPTY.replace("conversation_title", "other_title"))
    assert not instance_shown([ref], {"contact": "Paul"}, root)


def test_instance_node_selector_never_stores_the_value():
    root = header(EMPTY, "06 00 00 00 00")
    ref = title_ref(root, variables={"contact": "0600000000"})
    assert ref.selector is not None
    assert ref.selector.text is None and ref.selector.content_desc is None
    assert "06" not in ref.model_dump_json()
    assert ref.selector.resource_id.endswith("conversation_title")


def test_instance_node_json_roundtrip():
    ref = title_ref(header(EMPTY, "Paul"))
    assert InstanceNode.model_validate(ref.model_dump(mode="json")) == ref
    bare = InstanceNode(template="{contact}")
    assert bare.selector is None


# ---- automatic detection ------------------------------------------------------------


def test_detect_unique_node_outside_lists():
    root = header(EMPTY, "Julien")
    found = detect_instance_nodes(["contact"], {"contact": "Julien"}, root)
    assert [(t, n.resource_id.rsplit("/", 1)[-1]) for t, n in found] == [
        ("{contact}", "conversation_title")
    ]


def test_detect_ambiguous_or_absent_marks_nothing():
    two = parse_dump(
        EMPTY.replace('text="Paul"', 'text="Julien"', 1).replace(
            'content-desc="Retour"', 'content-desc="Julien"'
        )
    )
    assert detect_instance_nodes(["contact"], {"contact": "Julien"}, two) == []
    # only in a scrollable list (the conversations list): nothing
    assert (
        detect_instance_nodes(["contact"], {"contact": "Julien"}, parse_dump(LIST))
        == []
    )
    assert detect_instance_nodes(["contact"], {"contact": "Zoé"}, two) == []


def test_detect_skips_secret_file_short_and_typed_values():
    root = header(FILLED, "Al")
    assert detect_instance_nodes(["c"], {"c": "Al"}, root) == []
    assert (
        detect_instance_nodes(["c"], {"c": Secret("Marie")}, header(EMPTY, "Marie"))
        == []
    )
    f = File(path="/x/Marie")
    assert detect_instance_nodes(["c"], {"c": f}, header(EMPTY, "Marie")) == []
    # "Bonjour Paul" only lives in the editable field
    assert detect_instance_nodes(["m"], {"m": "Bonjour Paul"}, parse_dump(FILLED)) == []


# ---- merge -------------------------------------------------------------------------


def test_merge_keeps_every_template_and_prefers_later_selectors():
    sel_a = Selector(resource_id="a")
    sel_b = Selector(resource_id="b")
    old = [InstanceNode(template="{contact}", selector=sel_a)]
    new = [InstanceNode(template="{contact}"), InstanceNode(template="{p}")]
    merged = merge_nodes(old, new)
    assert merged == [
        InstanceNode(template="{contact}", selector=sel_a),
        InstanceNode(template="{p}"),
    ]
    merged = merge_nodes(old, [InstanceNode(template="{contact}", selector=sel_b)])
    assert merged == [InstanceNode(template="{contact}", selector=sel_b)]
    assert merge_nodes(old, []) == old


# ---- validation helpers -------------------------------------------------------------


def test_invalid_templates():
    names = {"contact", "message"}
    assert invalid_templates(["{contact}", " {message} "], names) == []
    assert invalid_templates(["{nope}"], names) == ["{nope}"]
    assert invalid_templates(["contact"], names) == ["contact"]
    assert invalid_templates(["{contact} {message}"], names) == ["{contact} {message}"]


def test_mismatch_hint_names_the_templates():
    assert mismatch_hint(["{contact}"]) == (
        "this screen is specific to {contact}: the shown instance does not match"
    )
    assert "{a}, {b}" in mismatch_hint(["{a}", "{b}"])


# ---- fix round 1: stricter digit rule, exact node match ------------------------------


@pytest.mark.parametrize(
    "value, shown, ok",
    [
        ("123456", "12 34 56 78", False),  # not right-bounded
        ("123456", "Order 123 456 789", False),
        ("1123456789", "2123456789", False),  # same length: full equality
        ("+33 6 12 34 56 78", "0612345678", True),  # lengths differ: trailing 9
        ("0612345678", "+44 6 12 34 56 78", True),
        ("0612345678", "06 12 34 56 789", False),
        ("0612345678", "07 00 00 00 06 12 34 56 78", True),
        ("123456", "Code 12 34 56", True),
        ("345678", "12 34 56 78", False),  # not left-bounded
        ("345678", "Code 34 56 78", True),
    ],
)
def test_digit_runs_are_right_bounded(value, shown, ok):
    assert value_shown_in(value, shown) is ok


def test_known_node_must_show_exactly_the_value():
    ref = title_ref(header(EMPTY, "Paul"))
    group = header(EMPTY, "Paul, Marie et Jean")
    assert not instance_shown([ref], {"contact": "Paul"}, group)
    assert instance_shown(["{contact}"], {"contact": "Paul"}, group)  # fallback
    assert instance_shown([ref], {"contact": "paul"}, header(EMPTY, "Paul !"))
    num = title_ref(header(EMPTY, "06 12 34 56 78"))
    root = header(EMPTY, "+33 6 12 34 56 78")
    assert instance_shown([num], {"contact": "0612345678"}, root)
    root = header(EMPTY, "Paul 06 12 34 56 78")
    assert not instance_shown([num], {"contact": "0612345678"}, root)


def test_snapshot_is_none_when_a_node_is_missing():
    from adb_atlas.instance import instance_snapshot

    gone = InstanceNode(template="{c}", selector=Selector(resource_id="x:id/gone"))
    root = header(EMPTY, "Maman")
    assert instance_snapshot([gone], root) is None
    ref = title_ref(root)
    assert instance_snapshot([ref], root) != instance_snapshot(
        [ref], header(EMPTY, "Papa")
    )
