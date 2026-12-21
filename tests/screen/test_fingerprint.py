import io
from pathlib import Path

import imagehash
from PIL import Image

from adb_atlas.screen.fingerprint import Fingerprint, compute_fingerprint, similarity
from adb_atlas.screen.parse import UiNode, iter_nodes, parse_dump

FIXTURES = Path(__file__).parent.parent / "fixtures" / "dumps"
PKG = "com.google.android.apps.messaging"


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def fp(name, act=".Main"):
    return compute_fingerprint(parse_dump(load(name)), PKG, act, (1080, 2400))


def _image(name: str) -> Image.Image:
    img = Image.new("L", (256, 256), 255)
    px = img.load()
    for x in range(256):
        for y in range(256):
            if name == "game_b":  # vertical stripes
                px[x, y] = 0 if (x // 16) % 2 == 0 else 255
            else:  # diagonal gradient with a dark block (not a degenerate checkerboard)
                px[x, y] = 0 if (40 <= x < 120 and 60 <= y < 180) else (x + y) // 2
    if name == "game_a_noisy":
        for i in range(5):
            px[3 + i * 7, 5 + i * 11] = 128
    return img


def png(name: str) -> bytes:
    buf = io.BytesIO()
    _image(name).save(buf, format="PNG")
    return buf.getvalue()


def sparse_fp(shot: bytes) -> Fingerprint:
    return compute_fingerprint(
        parse_dump(load("game_sparse.xml")),
        "com.game",
        None,
        (1080, 2400),
        screenshot=shot,
    )


def test_list_length_does_not_matter():
    assert fp("messages_list_3.xml").key == fp("messages_list_30.xml").key


def test_language_does_not_matter():
    assert fp("messages_list_3.xml").key == fp("messages_list_en.xml").key


def test_different_screens_differ():
    assert fp("messages_list_3.xml").key != fp("conversation_empty.xml").key
    assert (
        similarity(fp("messages_list_3.xml").paths, fp("conversation_empty.xml").paths)
        < 0.85
    )


def test_activity_is_part_of_key():
    assert fp("messages_list_3.xml", ".A").key != fp("messages_list_3.xml", ".B").key


def test_filled_field_same_screen():
    assert fp("conversation_empty.xml").key == fp("conversation_filled.xml").key


def test_non_sparse_has_no_phash():
    f = fp("messages_list_3.xml")
    assert not f.sparse and not f.key.startswith("phash:")
    assert all("phash:" not in p for p in f.paths)


def test_sparse_without_screenshot_falls_back_to_structure():
    f = compute_fingerprint(
        parse_dump(load("game_sparse.xml")), "com.game", None, (1080, 2400)
    )
    assert not f.sparse and not f.key.startswith("phash:")


def test_sparse_uses_phash():
    assert imagehash.phash(_image("game_a")) == imagehash.phash(_image("game_a_noisy"))
    assert imagehash.phash(_image("game_a")) != imagehash.phash(_image("game_b"))
    a = sparse_fp(png("game_a"))
    a2 = sparse_fp(png("game_a_noisy"))
    b = sparse_fp(png("game_b"))
    assert a.sparse and a.key.startswith("phash:com.game:")
    assert a.paths == frozenset({"phash:" + a.key.rsplit(":", 1)[1]})
    assert a.key == a2.key and a.key != b.key


def test_similarity():
    assert similarity(frozenset(), frozenset()) == 0.0
    assert similarity(frozenset("ab"), frozenset("ab")) == 1.0
    assert similarity(frozenset("ab"), frozenset("bc")) == 1 / 3


def _key(root):
    return compute_fingerprint(root, PKG, ".Main", (1080, 2400)).key


def test_decorative_row_variants_do_not_matter():
    root = parse_dump(load("messages_list_30.xml"))
    rows = [
        n for n in iter_nodes(root) if n.resource_id.endswith(":id/conversation_row")
    ]
    for row in rows[:2]:
        row.children.append(
            UiNode(
                index=-2,
                class_name="android.widget.ImageView",
                resource_id=PKG + ":id/unread_badge",
                parent=row,
            )
        )
    rows[5].children.append(
        UiNode(index=-2, class_name="android.widget.TextView", text="3", parent=rows[5])
    )
    assert _key(root) == fp("messages_list_3.xml").key


def test_cell_matters_outside_lists():
    root = parse_dump(load("messages_list_3.xml"))
    base = _key(root)
    fab = next(
        n for n in iter_nodes(root) if n.resource_id.endswith(":id/start_chat_fab")
    )
    fab.bounds = (30, 2050, 290, 2250)
    assert _key(root) != base
