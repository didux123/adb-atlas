"""Instance check (task 15): is the variable instance a screen is specific to shown?"""

import pytest
from helpers import read_fixture

from adb_atlas import File, Secret
from adb_atlas.engine.instance import (
    instance_shown,
    invalid_templates,
    mismatch_hint,
    normalise,
)
from adb_atlas.screen.parse import parse_dump

EMPTY = read_fixture("conversation_empty.xml")
FILLED = read_fixture("conversation_filled.xml")


def header(xml: str, title: str):
    return parse_dump(xml.replace('text="Paul"', f'text="{title}"'))


def test_normalise_keeps_letters_and_digits_only():
    assert normalise("  Jean-Pierre O'Neil ! ") == "jeanpierreoneil"
    assert normalise("06 12 34 56 78") == "0612345678"
    assert normalise("ÉLODIE") == "élodie"


@pytest.mark.parametrize(
    "shown, value",
    [
        ("06 12 34 56 78", "0612345678"),
        ("0612345678", "06 12 34 56 78"),
        ("06.12.34.56.78", "+33 6 12 34 56 78"),
        ("+33 6 12 34 56 78", "0612345678"),
        ("Paul", "paul"),
        ("Jean-Pierre", "jean pierre"),
        ("Conversation avec Marie Curie", "Marie Curie"),
    ],
)
def test_instance_shown_with_formatting_differences(shown, value):
    root = header(EMPTY, shown)
    assert instance_shown(["{contact}"], {"contact": value}, root)


@pytest.mark.parametrize(
    "shown, value",
    [
        ("06 00 00 00 00", "0612345678"),
        ("06 00 00 00 00", "+33 6 12 34 56 78"),
        ("Marie", "Paul"),
        ("12:42", "42"),  # short digit-only values must match exactly
    ],
)
def test_instance_not_shown(shown, value):
    root = header(EMPTY, shown)
    assert not instance_shown(["{contact}"], {"contact": value}, root)


def test_short_digit_value_matches_whole_digit_string():
    assert instance_shown(["{id}"], {"id": "42"}, header(EMPTY, "N° 42"))


def test_content_desc_counts_status_bar_and_typed_text_do_not():
    root = parse_dump(EMPTY.replace('content-desc="Retour"', 'content-desc="Julien"'))
    assert instance_shown(["{contact}"], {"contact": "Julien"}, root)
    # the clock lives in the system UI: never an instance
    assert not instance_shown(["{t}"], {"t": "12:00"}, header(EMPTY, "Marie"))
    # conversation_filled types "Bonjour Paul" in the editable field: the header
    # shows Marie, so Paul is NOT the shown instance
    assert not instance_shown(["{c}"], {"c": "Paul"}, header(FILLED, "Marie"))


def test_secret_never_shown_and_file_by_name():
    root = header(EMPTY, "0612345678")
    assert not instance_shown(["{contact}"], {"contact": Secret("0612345678")}, root)
    root = header(EMPTY, "plage.jpg")
    assert instance_shown(["{photo}"], {"photo": File(path="/tmp/x/plage.jpg")}, root)


def test_missing_or_empty_value_is_not_shown():
    root = header(EMPTY, "Paul")
    assert not instance_shown(["{contact}"], {}, root)
    assert not instance_shown(["{contact}"], {"contact": " !! "}, root)


def test_every_template_must_be_shown():
    root = header(EMPTY, "Paul")
    variables = {"contact": "Paul", "other": "Zoé"}
    assert instance_shown(["{contact}"], variables, root)
    assert not instance_shown(["{contact}", "{other}"], variables, root)
    assert instance_shown([], variables, root)  # generic screen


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
