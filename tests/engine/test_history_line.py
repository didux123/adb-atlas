"""What the AI is told of the actions already done."""

from adb_atlas.engine.serve import HISTORY_LABEL, history_line
from adb_atlas.recipe import RecipeStep
from adb_atlas.screen.parse import UiNode, parse_dump

ROWS = """<hierarchy><node class="ListView" bounds="[0,0][100,300]">
<node class="LinearLayout" clickable="true" bounds="[0,0][100,100]">
<node class="TextView" text="Data saving" bounds="[0,0][100,50]"/></node>
<node class="Switch" text="Autoplay" checkable="true" checked="true"
 clickable="true" bounds="[0,100][100,200]"/>
<node class="TextView" text="{long}" clickable="true" bounds="[0,200][100,300]"/>
</node></hierarchy>"""


def rows() -> list[UiNode]:
    return parse_dump(ROWS.replace("{long}", "x" * 200)).children[0].children


def test_rows_are_told_apart():
    row, switch, _ = rows()
    tap = RecipeStep(type="tap")
    assert history_line("Settings", tap, row) == 'Settings: tap "Data saving"'
    assert history_line("Settings", tap, switch) == 'Settings: tap "Autoplay" (was on)'


def test_label_is_bounded_and_swipes_say_where():
    line = history_line(None, RecipeStep(type="tap"), rows()[2])
    assert line == f'?: tap "{"x" * HISTORY_LABEL}…"'
    swipe = RecipeStep(type="swipe", direction="up")
    assert history_line("Settings", swipe) == "Settings: swipe up"
