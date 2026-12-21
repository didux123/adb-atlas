from pathlib import Path

import pytest

from adb_atlas.screen.parse import (
    InvalidDump,
    compact_elements,
    interactive_nodes,
    is_loading,
    iter_nodes,
    local_state,
    parse_dump,
)

FIXTURES = Path(__file__).parent.parent / "fixtures" / "dumps"


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_systemui_dropped():
    root = parse_dump(load("messages_list_3.xml"))
    assert all(n.package != "com.android.systemui" for n in iter_nodes(root))


def test_systemui_present_in_raw_fixture():
    assert "com.android.systemui" in load("messages_list_3.xml")


def test_broken_dumps_raise():
    for f in ("broken_empty.txt", "broken_null.txt"):
        with pytest.raises(InvalidDump):
            parse_dump(load(f))


def test_hierarchy_without_nodes_raises():
    with pytest.raises(InvalidDump):
        parse_dump('<?xml version="1.0"?><hierarchy rotation="0"></hierarchy>')


def test_trailing_adb_output_tolerated():
    xml = load("game_sparse.xml") + "\nUI hierchary dumped to: /dev/tty"
    assert len(list(iter_nodes(parse_dump(xml)))) == 2


def test_synthetic_root_and_indexes():
    root = parse_dump(load("messages_list_3.xml"))
    assert root.index == -1 and root.class_name == "hierarchy" and root.parent is None
    nodes = list(iter_nodes(root))
    assert [n.index for n in nodes] == list(range(len(nodes)))
    assert all(c.parent is root for c in root.children)


def test_bounds_and_flags_parsed():
    root = parse_dump(load("conversation_filled.xml"))
    send = next(n for n in iter_nodes(root) if n.content_desc == "Envoyer")
    assert send.bounds == (920, 2100, 1060, 2250)
    assert send.clickable and send.enabled and not send.editable


def test_sibling_rank_counts_same_class_only():
    root = parse_dump(load("messages_list_3.xml"))
    rows = [
        n for n in iter_nodes(root) if n.resource_id.endswith(":id/conversation_row")
    ]
    assert [r.sibling_rank for r in rows] == [0, 1, 2]
    assert [r.children[1].text for r in rows] == ["Paul", "Marie", "Julien"]
    # TextViews inside a row: ranks restart per parent
    assert [c.sibling_rank for c in rows[0].children] == [0, 0, 1, 2]


def test_editable_rules():
    root = parse_dump(load("conversation_empty.xml"))
    assert [n.class_name for n in interactive_nodes(root) if n.editable] == [
        "android.widget.EditText"
    ]
    pw = parse_dump(
        '<hierarchy rotation="0"><node index="0" text="" resource-id="" '
        'class="android.view.View" package="p" content-desc="" checkable="false" '
        'checked="false" clickable="false" enabled="true" focusable="true" focused="false" '
        'scrollable="false" long-clickable="false" password="true" selected="false" '
        'bounds="[0,0][10,10]" /></hierarchy>'
    )
    assert next(iter_nodes(pw)).editable


def test_interactive_nodes_messages_list():
    root = parse_dump(load("messages_list_3.xml"))
    ids = [n.resource_id.rsplit("/", 1)[-1] for n in interactive_nodes(root)]
    assert ids == [
        "search_box", "conversation_list", "conversation_row", "conversation_row",
        "conversation_row", "start_chat_fab",
    ]  # fmt: skip


def test_fixture_requirements():
    root = parse_dump(load("messages_list_3.xml"))
    assert any(n.resource_id.endswith(":id/start_chat_fab") for n in iter_nodes(root))
    assert (
        len(
            [
                n
                for n in iter_nodes(parse_dump(load("messages_list_30.xml")))
                if n.resource_id.endswith(":id/conversation_row")
            ]
        )
        == 30
    )
    nodes = interactive_nodes(parse_dump(load("compose_no_ids.xml")))
    assert len([n for n in nodes if n.clickable and not n.resource_id]) == 6


def test_local_state_changes_when_field_filled():
    a, b = (
        parse_dump(load("conversation_empty.xml")),
        parse_dump(load("conversation_filled.xml")),
    )
    assert local_state(a) != local_state(b)


def test_local_state_is_deterministic_sha1():
    s = local_state(parse_dump(load("conversation_empty.xml")))
    assert s == local_state(parse_dump(load("conversation_empty.xml")))
    assert len(s) == 40 and int(s, 16) >= 0


def test_local_state_ignores_list_content():
    assert local_state(parse_dump(load("messages_list_3.xml"))) == local_state(
        parse_dump(load("messages_list_en.xml"))
    )


def test_is_loading():
    assert is_loading(parse_dump(load("loading.xml")))
    assert not is_loading(parse_dump(load("messages_list_3.xml")))
    assert not is_loading(parse_dump(load("game_sparse.xml")))


def test_is_loading_ignores_invisible_progress_bar():
    xml = load("loading.xml").replace("[440,1100][640,1300]", "[0,0][0,0]")
    assert not is_loading(parse_dump(xml))


def test_compact_elements_indexes_match_nodes():
    root = parse_dump(load("popup_rate_app.xml"))
    lines = compact_elements(root)
    later = next(l for l in lines if 'text="Plus tard"' in l)
    idx = int(later.split()[0][1:])
    assert next(n for n in iter_nodes(root) if n.index == idx).text == "Plus tard"


def test_compact_elements_format():
    lines = compact_elements(parse_dump(load("popup_rate_app.xml")))
    line = next(l for l in lines if 'text="Noter"' in l)
    assert line.endswith("[560,1300,940,1440] clickable")
    assert " Button " in line and 'id="android:id/button1"' in line


def test_compact_elements_disabled_and_password():
    root = parse_dump(load("conversation_empty.xml"))
    send = next(l for l in compact_elements(root) if 'desc="Envoyer"' in l)
    assert "disabled" in send
    pw = parse_dump(
        '<hierarchy rotation="0"><node index="0" text="hunter2" resource-id="" '
        'class="android.widget.EditText" package="p" content-desc="" checkable="false" '
        'checked="false" clickable="true" enabled="true" focusable="true" focused="false" '
        'scrollable="false" long-clickable="false" password="true" selected="false" '
        'bounds="[0,0][10,10]" /></hierarchy>'
    )
    (line,) = compact_elements(pw)
    assert "hunter2" not in line and 'text="•••"' in line and "editable" in line


def test_compact_elements_skips_plain_containers():
    lines = compact_elements(parse_dump(load("game_sparse.xml")))
    assert lines == []


def test_systemui_only_dump_raises():
    xml = load("messages_list_3.xml")
    only = xml[: xml.index("</node>") + len("</node>")] + "</hierarchy>"
    assert "com.android.systemui" in only
    with pytest.raises(InvalidDump, match="no app nodes"):
        parse_dump(only)


def test_truncated_xml_raises():
    xml = load("messages_list_3.xml")
    with pytest.raises(InvalidDump):
        parse_dump(xml[: xml.index("<node", 400) + 20])


def test_error_noise_before_valid_xml_is_parsed():
    xml = "ERROR: java.lang.NullPointerException\n\tat foo.Bar(Bar.java:1)\n" + load(
        "game_sparse.xml"
    )
    assert len(list(iter_nodes(parse_dump(xml)))) == 2


# ---- I3: an empty field showing its hint as text (Android 8+) ----------------------


def test_hint_attribute_is_parsed_and_text_equal_to_hint_is_empty():
    hint = parse_dump(load("conversation_hint.xml"))
    edit = next(n for n in iter_nodes(hint) if n.editable)
    assert edit.hint == "Text message" and edit.text == "Text message"
    empty = parse_dump(load("conversation_empty.xml"))
    assert local_state(hint) == local_state(empty)


def test_field_texts_changes_with_typed_text_only():
    from adb_atlas.screen.parse import field_texts

    xml = load("conversation_hint.xml").replace(' hint="Text message"', "")
    before = parse_dump(xml)
    after = parse_dump(xml.replace('text="Text message"', 'text="ab"'))
    assert local_state(before) == local_state(after)  # no hint: both look "filled"
    assert field_texts(before) != field_texts(after)
    other_list = load("conversation_hint.xml").replace("On se voit demain ?", "Hop")
    assert field_texts(parse_dump(other_list)) == field_texts(
        parse_dump(load("conversation_hint.xml"))
    )
