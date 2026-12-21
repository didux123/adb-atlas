from pathlib import Path

from adb_atlas.contract import Secret, Selector
from adb_atlas.screen.parse import iter_nodes, parse_dump
from adb_atlas.screen.selector import build_selector, resolve_selector, structural_path

FIXTURES = Path(__file__).parent.parent / "fixtures" / "dumps"


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_resource_id_wins_across_languages():
    fr, en = (
        parse_dump(load("messages_list_3.xml")),
        parse_dump(load("messages_list_en.xml")),
    )
    fab = next(n for n in iter_nodes(fr) if n.resource_id.endswith("start_chat_fab"))
    sel = build_selector(fab, {}, "fr-FR")
    assert resolve_selector(sel, en, {}, "en-US").resource_id == fab.resource_id


def test_text_template_resolves_with_new_value():
    root = parse_dump(load("messages_list_3.xml"))
    row = next(n for n in iter_nodes(root) if n.text == "Paul")
    sel = build_selector(row, {"contact": "Paul"}, "fr-FR")
    assert sel.text == "{contact}"
    other = next(n for n in iter_nodes(root) if n.text == "Marie")
    assert (
        resolve_selector(sel, root, {"contact": "Marie"}, "fr-FR").index == other.index
    )


def test_literal_text_not_used_in_other_language():
    fr = parse_dump(load("popup_rate_app.xml"))
    en = parse_dump(load("popup_rate_app.xml").replace("Plus tard", "Later"))
    node = next(n for n in iter_nodes(fr) if n.text == "Plus tard")
    sel = build_selector(node, {}, "fr-FR").model_copy(
        update={"resource_id": None, "structural_path": None}
    )
    assert resolve_selector(sel, en, {}, "en-US") is None


def test_compose_structural_path():
    root = parse_dump(load("compose_no_ids.xml"))
    node = [n for n in iter_nodes(root) if n.clickable][3]
    assert (
        resolve_selector(build_selector(node, {}, None), root, {}, None).index
        == node.index
    )


def test_structural_path_format():
    root = parse_dump(load("compose_no_ids.xml"))
    node = next(n for n in iter_nodes(root) if n.clickable)
    path = structural_path(node)
    assert not path.startswith("#")
    assert all("[" in seg and seg.endswith("]") for seg in path.split("/"))
    assert "." not in path.split("[")[0]  # short class names


def test_structural_path_anchored_on_nearest_id_ancestor():
    root = parse_dump(load("messages_list_3.xml"))
    row_name = next(n for n in iter_nodes(root) if n.text == "Paul")
    assert structural_path(row_name) == (
        "#com.google.android.apps.messaging:id/conversation_row/TextView[0]"
    )


def test_node_with_own_id_is_anchored_on_ancestor_not_itself():
    root = parse_dump(load("messages_list_3.xml"))
    row = next(
        n for n in iter_nodes(root) if n.resource_id.endswith("conversation_row")
    )
    assert structural_path(row) == (
        "#com.google.android.apps.messaging:id/conversation_list/ViewGroup[0]"
    )


def test_top_level_node_without_anchor_has_no_prefix():
    root = parse_dump(load("messages_list_3.xml"))
    assert structural_path(root.children[0]) == "FrameLayout[0]"


def test_missing_variable_does_not_raise_and_does_not_match():
    root = parse_dump(load("messages_list_3.xml"))
    row = next(n for n in iter_nodes(root) if n.text == "Paul")
    sel = build_selector(row, {"contact": "Paul"}, "fr-FR").model_copy(
        update={"resource_id": None, "structural_path": None}
    )
    assert resolve_selector(sel, root, {}, "fr-FR") is None


def test_text_match_is_case_insensitive_and_stripped():
    root = parse_dump(load("popup_rate_app.xml"))
    node = next(n for n in iter_nodes(root) if n.text == "Plus tard")
    sel = build_selector(node, {}, "fr-FR").model_copy(
        update={"resource_id": None, "structural_path": None, "text": "  PLUS TARD "}
    )
    assert resolve_selector(sel, root, {}, "fr-FR").index == node.index


def test_secret_value_is_templatized():
    root = parse_dump(load("messages_list_3.xml"))
    row = next(n for n in iter_nodes(root) if n.text == "Paul")
    sel = build_selector(row, {"pw": Secret("Paul")}, None)
    assert sel.text == "{pw}"


def test_resource_id_ambiguity_disambiguated_by_text():
    root = parse_dump(load("messages_list_3.xml"))
    marie = next(n for n in iter_nodes(root) if n.text == "Marie")
    sel = build_selector(marie, {}, "fr-FR")
    assert resolve_selector(sel, root, {}, "fr-FR").index == marie.index


def test_resource_id_ambiguity_falls_back_to_structural_path():
    root = parse_dump(load("messages_list_3.xml"))
    names = [n for n in iter_nodes(root) if n.resource_id.endswith("conversation_name")]
    sel = build_selector(names[1], {}, "fr-FR").model_copy(update={"text": "Inconnu"})
    # other (or unknown) language, text matches nothing: ambiguous ids; paths are
    # identical, so first in preorder wins
    assert resolve_selector(sel, root, {}, "en-US").index == names[0].index
    assert resolve_selector(sel, root, {}, None).index == names[0].index
    # same language: the literal text is checked, never "the first row"
    assert resolve_selector(sel, root, {}, "fr-FR") is None


# ---- I1: same-locale literal selectors are strict ----------------------------------


def test_same_locale_literal_text_never_falls_back_to_another_row():
    root = parse_dump(load("messages_list_3.xml"))
    sel = Selector(
        resource_id="com.google.android.apps.messaging:id/conversation_name",
        text="Zoé",
        locale="fr-FR",
    )
    assert resolve_selector(sel, root, {}, "fr-FR") is None  # was "Paul"
    marie = resolve_selector(
        sel.model_copy(update={"text": "Marie"}), root, {}, "fr-FR"
    )
    assert marie is not None and marie.text == "Marie"


def test_same_locale_strict_at_structural_stage():
    root = parse_dump(load("compose_no_ids.xml"))
    node = next(n for n in iter_nodes(root) if n.text and not n.resource_id)
    sel = build_selector(node, {}, "fr-FR").model_copy(update={"text": "Ailleurs"})
    assert resolve_selector(sel, root, {}, "fr-FR") is None
    assert resolve_selector(sel, root, {}, "de-DE") is node


def test_same_locale_ignores_an_editable_fields_text():
    empty = parse_dump(load("conversation_hint.xml"))
    edit = next(n for n in iter_nodes(empty) if n.editable)
    sel = build_selector(edit, {}, "fr-FR")
    assert sel.text is None  # the hint shown as text is not a label
    stale = sel.model_copy(update={"text": "Text message"})  # stored before the fix
    filled = parse_dump(load("conversation_filled.xml"))
    node = resolve_selector(stale, filled, {}, "fr-FR")
    assert node is not None and node.text == "Bonjour Paul"


def _paul_selector(root):
    paul = next(n for n in iter_nodes(root) if n.text == "Paul")
    return build_selector(paul, {"contact": "Paul"}, "fr-FR")


def test_templated_absent_value_returns_none_multi_row():
    root = parse_dump(load("messages_list_3.xml"))
    sel = _paul_selector(root)
    assert sel.text == "{contact}"
    assert resolve_selector(sel, root, {"contact": "Absent"}, "fr-FR") is None


def test_templated_absent_value_returns_none_single_row():
    root = parse_dump(load("messages_list_3.xml"))
    sel = _paul_selector(root)
    lst = next(
        n for n in iter_nodes(root) if n.resource_id.endswith("conversation_list")
    )
    lst.children = lst.children[:1]  # only the Paul row remains
    assert (
        len(
            [n for n in iter_nodes(root) if n.resource_id.endswith("conversation_name")]
        )
        == 1
    )
    assert resolve_selector(sel, root, {"contact": "Absent"}, "fr-FR") is None
    assert resolve_selector(sel, root, {"contact": "Paul"}, "fr-FR").text == "Paul"


def test_templated_missing_variable_returns_none_despite_resource_id():
    root = parse_dump(load("messages_list_3.xml"))
    sel = _paul_selector(root)
    assert resolve_selector(sel, root, {}, "fr-FR") is None
