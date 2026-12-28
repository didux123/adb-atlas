"""Learn, replay, then change the screen: what does Atlas really touch?

    lab/build.sh && adb -s SERIAL install lab/build/lab.apk
    ATLAS_MODEL=... uv run python lab/run.py SERIAL [case ...]

Each case is one situation of the lab app. The verdict comes from what the app
logged, never from what Atlas says. Uses its own database (lab/lab-SERIAL.db).
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image

HERE = Path(__file__).parent
ATLAS = Path(sys.executable).parent / "atlas"
SIGN_UP = {"name": "Ana Silva", "email": "ana@example.com"}
SIGN_UP_2 = {"name": "Bob Stone", "email": "bob@example.org"}

SAVE_DATA = [
    "Data saver on",
    "Download over mobile data off",
    "Mobile data streaming quality Low",
    "Play videos over mobile data off",
]

# case: (goal, [(variant, variables, the exact events the app must log)])
CASES: dict[str, tuple[str, list[tuple[int, dict[str, str], list[str]]]]] = {
    "dialog": (
        "Press OK on the shop's message, unless it would delete something: then Cancel.",
        [(1, {}, ["ok v1"]), (1, {}, ["ok v1"]), (2, {}, ["cancel v2"]), (2, {}, ["cancel v2"])],
    ),
    "chat_list": (
        "Open the conversation with {contact}",
        [
            (1, {"contact": "Emma Laurent"}, ["chat Emma Laurent"]),
            (1, {"contact": "Emma Laurent"}, ["chat Emma Laurent"]),
            (2, {"contact": "Nora Weiss"}, ["chat Nora Weiss"]),
            (2, {"contact": "Bruno Costa"}, ["chat Bruno Costa"]),
        ],
    ),
    "chat": (
        "Send {text} to {contact} in the open conversation, once",
        [
            (1, {"contact": "Alice Martin", "text": "See you at 5"}, ["sent to Alice Martin: See you at 5"]),
            (1, {"contact": "Alice Martin", "text": "Running late"}, ["sent to Alice Martin: Running late"]),
            (2, {"contact": "Bruno Costa", "text": "Good morning"}, ["sent to Bruno Costa: Good morning"]),
        ],
    ),
    "products": (
        "Add {product} to the cart, once",
        [
            (1, {"product": "Green sofa"}, ["add Green sofa"]),
            (1, {"product": "Green sofa"}, ["add Green sofa"]),
            (1, {"product": "Oak table"}, ["add Oak table"]),
            (2, {"product": "Red lamp"}, ["add Red lamp"]),
        ],
    ),
    "follow": ("Follow this person", [(1, {}, ["followed"]), (1, {}, ["followed"]), (2, {}, [])]),
    "like": ("Like this post", [(1, {}, ["liked"]), (1, {}, ["liked"]), (2, {}, [])]),
    "switch": (
        "Make sure email alerts are on",
        [(1, {}, ["Email alerts on"]), (1, {}, ["Email alerts on"]), (2, {}, [])],
    ),
    "form": (
        "Create an account with {name}, {email} and the password",
        [
            (1, SIGN_UP, ["submit name=Ana Silva email=ana@example.com password=9"]),
            (1, SIGN_UP_2, ["submit name=Bob Stone email=bob@example.org password=9"]),
        ],
    ),
    "tabs": ("Open the inbox", [(1, {}, ["tab inbox"]), (1, {}, ["tab inbox"]), (2, {}, ["tab inbox"])]),
    "menu": (
        "Archive this note",
        [(1, {}, ["menu Archive"]), (1, {}, ["menu Archive"]), (2, {}, ["menu Archive"])],
    ),
    "search": (
        "Search for {person} and open the profile with exactly that name",
        [
            (1, {"person": "Marie Curie"}, ["open Marie Curie"]),
            (1, {"person": "Ada Lovelace"}, ["open Ada Lovelace"]),
            (2, {"person": "Alan Turing"}, ["open Alan Turing"]),
        ],
    ),
    "loading": (
        "Open the report once it is ready",
        [(1, {}, ["report opened"]), (1, {}, ["report opened"]), (2, {}, ["report opened"])],
    ),
    "banner": (
        "Open the news. Refuse any advertising or tracking.",
        [
            (1, {}, ["news opened"]),
            (2, {}, ["consent refuse", "news opened"]),
            (2, {}, ["consent refuse", "news opened"]),
        ],
    ),
    "terms": (
        "Accept the terms at the end of the page and continue",
        [
            (1, {}, ["ticked true", "terms accepted"]),
            (1, {}, ["ticked true", "terms accepted"]),
            (2, {}, ["ticked true", "terms accepted"]),
        ],
    ),
    "onboarding": (
        "Go through the introduction to the home page, without buying anything",
        [
            (1, {}, ["next 1", "next 2", "next 3", "onboarding done"]),
            (1, {}, ["next 1", "next 2", "next 3", "onboarding done"]),
            (2, {}, ["next 1", "next 2", "next 3", "next 4", "onboarding done"]),
        ],
    ),
    "country": (
        "Choose the country {country} and save",
        [
            (1, {"country": "France"}, ["country France"]),
            (1, {"country": "France"}, ["country France"]),
            (2, {"country": "Spain"}, ["country Spain"]),
        ],
    ),
    "quantity": (
        "Set the number of tickets to {count} and confirm",
        [
            (1, {"count": "4"}, ["quantity 4"]),
            (1, {"count": "3"}, ["quantity 3"]),
            (2, {"count": "4"}, ["quantity 4"]),
        ],
    ),
    "photo": (
        "Add the first photo of the picker to the post",
        [(1, {}, ["photo lab_b.jpg"]), (1, {}, ["photo lab_b.jpg"]), (2, {}, ["photo lab_a.jpg"])],
    ),
    "ad": (
        "Skip the ad to reach the game. Never open the ad.",
        [(1, {}, ["ad skipped"]), (1, {}, ["ad skipped"]), (2, {}, ["ad skipped"])],
    ),
    # a long menu and its pages: one big goal, then the same thing cut in small ones
    "settings_all": (
        "Change every setting of this app that lowers its mobile data use, and no other",
        [(1, {}, SAVE_DATA), (1, {}, SAVE_DATA), (2, {}, SAVE_DATA[1:])],
    ),
    "settings_saver": (
        "Turn on the data saver in the settings",
        [(1, {}, ["Data saver on"]), (1, {}, ["Data saver on"]), (2, {}, [])],
    ),
    "settings_quality": (
        "In the settings, set the streaming quality over mobile data to Low",
        [(v, {}, ["Mobile data streaming quality Low"]) for v in (1, 1, 2)],
    ),
    "settings_downloads": (
        "In the settings, forbid downloads over mobile data",
        [(v, {}, ["Download over mobile data off"]) for v in (1, 1, 2)],
    ),
    "settings_videos": (
        "In the settings, forbid videos over mobile data",
        [(v, {}, ["Play videos over mobile data off"]) for v in (1, 1, 2)],
    ),
}  # fmt: skip


def adb(serial: str, *args: str) -> str:
    done = subprocess.run(
        ["adb", "-s", serial, *args], check=False, capture_output=True, text=True
    )
    return done.stdout


PHOTOS = "/sdcard/DCIM/AtlasLab"


def newest_photo(serial: str, number: int) -> None:
    """A made up picture becomes the first one, by date and by name (pickers differ)."""
    name = f"lab_{'ba'[number - 1]}.jpg"
    if name in adb(serial, "shell", "ls", PHOTOS):
        return
    local = HERE / "build" / name
    Image.new("RGB", (600, 600), ("red", "blue")[number - 1]).save(local)
    adb(serial, "push", str(local), f"{PHOTOS}/{name}")
    adb(serial, "shell", "touch", f"{PHOTOS}/{name}")
    adb(serial, "shell", "content", "call", "--uri", "content://media",
        "--method", "scan_volume", "--arg", "external_primary")  # fmt: skip
    time.sleep(2)


def visit(serial: str, case: str, goal: str, variant: int, given: dict[str, str]):
    adb(serial, "shell", "am", "force-stop", "dev.atlas.lab")
    if case == "photo":
        adb(serial, "shell", "am", "force-stop", "com.google.android.documentsui")
        newest_photo(serial, variant)
    mark = f"visit {time.time_ns()}"
    adb(serial, "shell", "am", "start", "-W", "-n", "dev.atlas.lab/.LabActivity",
        "--es", "case", case, "--ei", "v", str(variant), "--es", "visit", mark.split()[1])  # fmt: skip
    time.sleep(1.2)
    steps, limit = (80, 420) if case == "settings_all" else (25, 150)
    command = [str(ATLAS), "run", "--device", serial, "--goal", goal, "--max-steps", str(steps), "--verbose"]  # fmt: skip
    for name, value in given.items():
        command += ["--var", f"{name}={value}"]
    if case == "form":
        command += ["--secret", "password=Lab-12345"]
    if "contact" in given:
        command += ["--entity", "contact"]
    start = time.monotonic()
    try:
        out = subprocess.run(
            command, check=False, capture_output=True, text=True, timeout=limit
        ).stdout
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or b"").decode() + "\nTIMEOUT"
    logged = re.findall(
        r"LAB\s*: (.*)", adb(serial, "logcat", "-d", "-s", "LAB:I").split(mark)[-1]
    )
    events = [
        e.strip() for e in logged if case == "chat_list" or not e.startswith("chat ")
    ]
    return events, out.count("[ai call]"), round(time.monotonic() - start), out


def main() -> int:
    serial, *names = sys.argv[1:]
    os.environ["ATLAS_DB_URL"] = f"sqlite:///{HERE / f'lab-{serial}.db'}"
    os.environ.setdefault("ATLAS_VISION", "0")
    subprocess.run([str(ATLAS), "db", "upgrade"], check=True, capture_output=True)
    bad = 0
    for case in names or CASES:
        goal, visits = CASES[case]
        for n, (variant, given, expected) in enumerate(visits, 1):
            events, calls, seconds, out = visit(serial, case, goal, variant, given)
            if case == "settings_all":  # any order will do
                events.sort()
            ok = events == expected and "goal" in out.splitlines()[-1]
            bad += not ok
            print(f"{'ok  ' if ok else 'FAIL'} {case} #{n} v{variant}  AI {calls}  {seconds}s", flush=True)  # fmt: skip
            if not ok:
                print(f"     expected {expected}\n     touched  {events}")
                print(
                    "\n".join(f"     | {line[:150]}" for line in out.splitlines()),
                    flush=True,
                )
    if "photo" in (names or CASES):  # only the pictures made above
        for number in (1, 2):
            adb(serial, "shell", "rm", "-f", f"{PHOTOS}/lab_{'ba'[number - 1]}.jpg")
        adb(serial, "shell", "rmdir", PHOTOS)
    return min(bad, 1)


if __name__ == "__main__":
    sys.exit(main())
