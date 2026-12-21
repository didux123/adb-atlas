from adb_atlas.knowledge.store import ScreenRecord
from adb_atlas.web.tree import build_tree

IDS = {}


def screens(*names, obstacle=()):
    out = []
    for i, n in enumerate(names, start=1):
        IDS[n] = i
        out.append(ScreenRecord(i, "p", None, n, "", n in obstacle))
    return out


def t(a, b, goal="", action=None):
    return {
        "from_screen": IDS[a],
        "to_screen": IDS[b],
        "goal": goal,
        "action": action or {"type": "tap"},
        "count": 1,
    }


def test_tree_handles_cycles():
    roots = build_tree(screens("A", "B", "C"), [t("A", "B"), t("B", "A"), t("A", "C")])
    assert len(roots) == 1 and roots[0].name == "A"
    assert [c.name for c in roots[0].children] == ["B", "C"]
    assert roots[0].children[0].links == [IDS["A"]]


def test_unreachable_screen_is_extra_root():
    roots = build_tree(screens("A", "B", "Z"), [t("A", "B")])
    assert [r.name for r in roots] == ["A", "Z"]


def test_root_is_launch_app_target():
    scr = screens("A", "B", "L")
    trs = [
        t("A", "B"),
        t("A", "L", action={"type": "launch_app"}),
        t("B", "L", action={"type": "launch_app"}),
        t("A", "B", action={"type": "launch_app"}),
    ]
    trs[2]["count"] = 5
    roots = build_tree(scr, trs)
    assert roots[0].name == "L"


def test_explicit_root_and_obstacle_flag():
    roots = build_tree(
        screens("A", "B", obstacle=("B",)), [t("A", "B")], root_id=IDS["B"]
    )
    assert roots[0].name == "B" and roots[0].is_obstacle
    assert [r.name for r in roots] == ["B", "A"]


def test_empty():
    assert build_tree([], []) == []


def test_tree_root_and_flag_follow_is_home():
    out = screens("A", "B")
    out[1] = ScreenRecord(IDS["B"], "p", None, "B", "", False, is_home=True)
    roots = build_tree(out, [t("A", "B")])
    assert roots[0].name == "B" and roots[0].is_home is True
    assert roots[1].name == "A" and roots[1].is_home is False
