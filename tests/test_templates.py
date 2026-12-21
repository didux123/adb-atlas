import pytest

from adb_atlas.contract import File, Secret
from adb_atlas.templates import literal_leaks, render, templatize

V = {"contact": "Paul", "message": "Salut à toi", "code": Secret("9876"), "photo": File(path="/tmp/plage.jpg")}


def test_render_resolves_all_kinds():
    assert render("Envoyer {message} à {contact}", V) == "Envoyer Salut à toi à Paul"
    assert render("{code}", V) == "9876"
    assert render("{photo}", V) == "plage.jpg"


def test_render_unknown_variable_raises():
    with pytest.raises(KeyError):
        render("{nope}", V)


def test_templatize_whole_tokens_only():
    assert templatize("Paul", V) == "{contact}"
    assert templatize("Paulette", V) == "Paulette"
    assert templatize("Salut à toi Paul", V) == "{message} {contact}"


def test_templatize_ignores_short_empty_and_secret_values():
    v = {"a": "Al", "b": "", "c": "x", "code": Secret("9876")}
    assert templatize("Alice x 9876", v) == "Alice x 9876"
    assert templatize("Al", v) == "{a}"


def test_literal_leaks():
    assert literal_leaks("Taper Paul", V) == ["contact"]
    assert literal_leaks("Taper {contact}", V) == []
