# ADB Atlas: reference

**English** · [Français](reference.fr.md)

The whole contract, in detail. To discover the project, start with the [README](../README.md).

Your tool gives Atlas a **goal** ("Send {message} to {contact}", "Post {photo} with the description {description}"), **variables**, and what it sees on screen (UI Automator dump and screenshot). Atlas answers with **the next action** to run. It:

- recognises screens whatever the language (displayed text is not part of the fingerprint);
- learns the paths that work and replays them **without AI**;
- asks an AI (any provider, through LiteLLM) only on unknown screens;
- can also reach a known screen **through the graph**, with no AI call at all;
- keeps a **profile per phone** (model, Android version, installed apps), so the AI opens an app with `launch_app` instead of looking for it on screen.

Full design: [design notes](superpowers/specs/2026-12-21-adb-atlas-design.md) (in French). Testing on a phone: [checklist](e2e-checklist.md).

## Installation

In another project:

```bash
uv add adb-atlas
```

To work on Atlas itself:

```bash
uv sync
uv run pytest && uv run ruff check .
```

## Database

Atlas stores screens, recipes and runs in PostgreSQL. Locally:

```bash
docker compose up -d db          # Postgres 16 on localhost:54329 (user/password/database: atlas)
cp .env.example .env             # then export the variables (see below)
uv run atlas db upgrade          # applies the migrations
```

Tests that need Postgres **create their own temporary database** (`atlas_test_<id>`) and drop it afterwards: they never touch the `atlas` database. Just give them the URL of the **server** (database `/postgres`):

```bash
export ATLAS_TEST_PG_URL=postgresql+psycopg://atlas:atlas@localhost:54329/postgres
```

## Configuration

| Variable | Role |
|---|---|
| `ATLAS_DB_URL` | SQLAlchemy URL of the database (required), e.g. `postgresql+psycopg://atlas:atlas@localhost:54329/atlas` |
| `ATLAS_MODEL` | AI model in LiteLLM's `provider/model` format, or a comma-separated fallback chain (`mistral/mistral-5-flash,gemini/gemini-2.5-flash`): the first provider that answers is kept. Not needed for graph navigation |
| `ATLAS_VISION` | `1` (default) also sends the screenshot to the AI; `0` for a model without image support |

Provider keys go in **each provider's standard variable** (Atlas does not read them itself).

### Switching AI provider

Atlas is LLM-agnostic. Change `ATLAS_MODEL` and the matching key, nothing else. Recipes already learned do not depend on the model.

```bash
# Mistral
export ATLAS_MODEL=mistral/mistral-large-latest      MISTRAL_API_KEY=...
# Gemini
export ATLAS_MODEL=gemini/gemini-2.5-flash           GEMINI_API_KEY=...
# OpenAI
export ATLAS_MODEL=openai/gpt-4o                     OPENAI_API_KEY=...
# Anthropic
export ATLAS_MODEL=anthropic/claude-sonnet-5-6       ANTHROPIC_API_KEY=...
# Ollama (local; choose a vision model, otherwise ATLAS_VISION=0)
export ATLAS_MODEL=ollama/llama3.2-vision            OLLAMA_API_BASE=http://localhost:11434
```

Model names change over time: see LiteLLM's list for each provider. Any other provider LiteLLM supports (DeepSeek, Qwen, Grok, Groq, OpenRouter…) is configured the same way.

## Integrating it into your tool

```python
from adb_atlas import Atlas, AtlasConfig, File, Observation, Outcome, Secret

atlas = Atlas.from_env()
# or: Atlas(AtlasConfig(db_url="postgresql+psycopg://…", model="mistral/mistral-large-latest"))

run = atlas.start_run(
    device_id="emulator-5554",                    # any identifier chosen by the caller
    goal="Send {message} to {contact}",           # goal template: a STABLE string between runs
    variables={"contact": "Paul", "message": "Hi"},
    entity_vars=["contact"],                      # optional: variables that name an entity
    # another example:
    # goal="Post {photo} with the description {description}",
    # variables={"photo": File(path="/local/path/beach.jpg"), "description": "Holidays"},
)

while True:
    obs = Observation(
        ui_dump=xml_str,              # output of `uiautomator dump`
        screenshot=png_bytes,         # optional but recommended
        package="com.google.android.apps.messaging",
        activity=".ui.ConversationListActivity",   # optional (dumpsys)
        screen_size=(1080, 2400),
        locale="en-US",               # optional
        # device_info=DeviceInfo(…),  # optional, on the 1st observation: see "Device profile"
    )
    action = run.next_step(obs)
    if action.type in ("done", "failed"):
        break
    if action.type == "need_variable":
        # your tool gets the value, then Atlas is asked again on the same screen
        run.provide({action.missing.name: ask(action.missing.description)})
        continue
    outcome = my_tool.execute(action)             # the caller runs the action (query included)
    run.report(outcome)                           # Outcome(ok=True) or Outcome(ok=False, error="…")

# Here Atlas returned `done` or `failed`: the run is ALREADY closed, nothing else to call.
```

Caller's own safeguard: your tool refuses an action and stops by itself with `finish("aborted")` (the only other call to `finish` is the optional override `finish("done")`, see the contract):

```python
while True:
    action = run.next_step(observation())
    if action.type in ("done", "failed"):
        break
    if my_safeguard_refuses(action):   # e.g. the final send is blocked
        run.finish("aborted")          # confirms the steps already run
        break
    run.report(my_tool.execute(action))
```

Contract:

- **Atlas decides when the goal is reached.** It recognises the final screen it has learned (e.g. the message appears in the conversation) and returns `done`. The calling tool does not need to be clever: it loops until `done` or `failed`. A `done` from the AI on an unknown screen becomes the terminal screen learned for that goal, provided at least one step of the goal was run earlier in the run.
- `run.finish("aborted")` is for **your own safeguard**: your tool stops by itself (final send blocked). The steps already run are still confirmed as learned; the last action proposed but not run is not.
- `run.finish("aborted", learn=False)` is for a **cancellation by a person** (they may have stopped because the path was wrong): none of its steps is confirmed. This is what Ctrl-C in the CLI and **Arrêter** in the console do.
- When Atlas returns `done` or `failed`, **the run is already closed**: do not call `finish`. Calling `finish` with *another* status after `done`/`failed` raises `RunFinishedError`; repeating the *same* status has no effect.
- `run.finish("done")` is an optional override: you declare the goal reached yourself.
- A run that never ends (crash) expires after `run_timeout` (30 min by default, or the `timeout` given to `start_run`) and is not confirmed. Expiry applies **to the database row** (at the next `start_run`/`navigate` of any process): a `Run` object still alive whose row was set to `expired` by another process (idle longer than `run_timeout` between two calls) **keeps writing** its steps, then its final status and confirmations. Set `run_timeout` above the longest possible pause between two `next_step` calls; for an occasional long wait (code received by email…), prefer the `timeout` of `start_run` (7 days at most), specific to that run.
- After `done`/`failed`, `next_step`/`report` raise `RunFinishedError`.
- `max_steps` (30 by default, `AtlasConfig.max_steps`) limits the length of a run: beyond it, `failed`.
- A screen that looks like it is loading gets 4 `wait`s in a row, then it is handled like any other (a progress bar can be part of the page). A dump without any app element (locked phone, system interface) gets 8 `wait`s, then `failed` with that reason.

### Safeguards are the caller's job

Atlas finds and learns the path; **it does not judge whether an action is risky**. If your tool must not send, pay or delete without approval, it is up to your tool to block that action, then call `run.finish("aborted")`.

### Variable types

| Type | Use |
|---|---|
| `str` | text as is; may appear in the goal (`{contact}`) and in learned selectors |
| `Secret("…")` | password, code… **Never sent to the AI, never stored** (the database and the web page show `***`). Not shown by `repr`/`str` |
| `File(path="/local/path", mime=None)` | file to send to the phone, through the `push_file` action |

### Actions and what the caller must do

`action.source` is `"atlas"` (replayed from a learned recipe) or `"ai"` (decided by the AI). `action.reason` gives a short explanation for your logs. Coordinates, if any, are in `action.target` (`selector`, `bounds` resolved on the current screen, `rel_point` as a fallback).

| `type` | What the caller does |
|---|---|
| `tap` | tap `target` (centre of `bounds`) |
| `long_press` | long press on `target` |
| `type_text` | type `action.text` (variables already resolved) into the target field. `action.secret_in_plain_field` is true when the text holds a `Secret` and the field is not a password field: normal for a code or a password shown in clear, suspicious in a chat; it is up to your tool to refuse it |
| `swipe` | swipe in `action.direction` = **the direction the FINGER moves** (`"up"` scrolls to items further down). Atlas asks for another swipe until the target is visible (up to `max_scrolls`) |
| `back` | Back key |
| `home` | Home key |
| `launch_app` | launch `action.package`. If `action.cold` is true: **force-stop the app, then launch it** (uiautomator2 `app_start(pkg, stop=True)`, or `am force-stop <pkg>` then launch), so it opens on its main screen and not on the last screen it would resume |
| `wait` | sleep about 1 s then observe again (loading, invalid screen); do not treat it as an error |
| `push_file` | copy `action.file_path` to the phone (e.g. `/sdcard/Pictures/…`) **and trigger media indexing**, so the photo appears **first** in the picker. The learned recipe then says "first item", valid whatever the file |
| `query` | a **question to the phone**, from a closed list (`action.query`): run it, then answer with `run.report(Outcome(ok=True, data=…))`, see "Device profile"; does not change the screen |
| `need_variable` | something is missing (`action.missing`: `name`, `description`, `kind`, `secret`, `options`): get the value, call `run.provide({name: value})` then `next_step` again, or give up with `finish("aborted")`. See "Inputs provided by the caller" |
| `done` | goal reached: stop the loop |
| `failed` | impossible (reason in `action.reason`) or `max_steps` exceeded: stop the loop |

After each action you run, call `run.report(Outcome(ok=...))`. A failure (element not found, ADB exception) must be reported with `ok=False`: Atlas then changes strategy.

### Inputs provided by the caller (code received by email or SMS, password, choice)

Some things Atlas cannot know: the verification code sent by email, a password, which account to pick. Declare the ones your tool can obtain with `resolvables`; the AI **reuses these names** in `need_variable`, so your tool can connect each name to its own "resolver". For anything not declared, the AI makes up a short snake_case name.

`action.missing.kind` is `text`, `otp_email`, `otp_sms`, `password`, `choice` (`options` = the visible choices, 20 at most) or `file`. `secret` is always true for `otp_*` and `password`: `provide()` then wraps a plain `str` in a `Secret` (never sent to the AI, never stored).

"Code by email" scenario, end to end:

1. First run: on the code screen, the AI answers `need_variable` `otp_email` (`kind="otp_email"`). The run stays `running` while your tool waits for the email.
2. Your tool calls `run.provide({"otp_email": code})`; the AI is asked again and learns "type `{otp_email}` + Confirm". The learned step keeps what was asked (name, kind, secret, description).
3. Later runs: on reaching this screen without `otp_email`, Atlas returns the same `need_variable` **by itself**, **without calling the AI**; after `provide()`, the recipe resumes at this step, still without AI. Names therefore stay stable from one run to the next.

```python
from datetime import timedelta
from adb_atlas import ResolvableSpec

run = atlas.start_run(
    "emulator-5554", "Sign in to {account}", {"account": "me@example.com"},
    resolvables=[ResolvableSpec(name="otp_email", kind="otp_email",
                                description="code received by email")],
    timeout=timedelta(hours=1),        # long wait: the run does not expire
)
while True:
    action = run.next_step(observation())
    if action.type in ("done", "failed"):
        break
    if action.type == "need_variable":
        if action.missing.name == "otp_email":
            code = fetch_code_from_mailbox()       # your function, may block
            run.provide({"otp_email": code})       # str wrapped in a Secret
            continue
        run.finish("aborted")                      # something your tool cannot provide
        break
    run.report(my_tool.execute(action))
```

`timeout` replaces `run_timeout` for this run only (column `runs.timeout_s`, 7 days at most, otherwise `ValueError`): each run expires on its own schedule. The secrecy declared by the caller wins: if `pwd` is declared as `password` and the AI asks for `pwd` as `text`, the request becomes `password`, secret (and the learned step keeps that). Descriptions and choices written by the AI are stripped of control characters (200 characters at most for the description). A global obstacle (popup) never emits `need_variable`: if it lacks a variable, the AI is consulted.

### Variables created by Atlas (username, password, code)

For a sign-up, you can let Atlas **create** some variables instead of providing them: `start_run(..., generate=[...])`. A plain `str` means `GenerateSpec(name=..., kind="text")`.

- `text` (username, display name…): the AI writes the value, following the constraints visible on screen and the `hint`; it returns it in the `generated` field of its answer (100 printable characters at most, otherwise the answer is invalid and asked again), while the recipe always types `{username}`, never the value. If a recipe needs the value and the AI did not give it, Atlas makes **one** more call with the hint `generate username`; still nothing: the usual `need_variable`. Once created, it is a normal text variable (stored in clear, shown to the AI like the others). A created date can be the target of an `adjust` (see below). A value the AI gives in `generated` for a name absent from `generate` is ignored: if the recipe uses that name, Atlas asks your tool for it with `need_variable` (`file` for a file upload, `password` and secret for a password field; a name equal to a secret kind, `password`, `otp_sms` or `otp_email`, is asked with that kind, and a password or code created by Atlas stays secret in the recipe).
- `password`: drawn **locally** (`secrets`), 16 characters by default (`GenerateSpec.length`, or a number / range in the hint: `12`, `8-12` → 12; limited to 6–64; in the CLI and console `pwd:password:12`) with at least one uppercase letter, one lowercase letter, one digit and one symbol among `!@#%*-_`; `code`: 6 digits by default (same rule, limited to 4–12). These are `Secret`s: never sent to the AI, masked in the database, the log and the output.
- The name must be neither a provided variable nor a `resolvables` entry (`ValueError`).
- **Regeneration**: if the AI refuses the value (`need_variable` on that name, for example "username already taken", possibly with a new value in `generated`), it is replaced (text: by the AI; password/code: new draw), 5 times at most per name and per run; after that, the usual `need_variable` (your tool provides the value, or the run stops) and the value in use is kept. An unsolicited new text value is ignored. A password or code is only regenerated on the screen where it was first typed: elsewhere (for example the sign-in screen), the request goes to your tool, so the real password is never silently replaced. A value given by `provide()` is never replaced. Old secret values (regenerated or replaced by `provide()`) stay masked everywhere: the screen may still show them.
- **Replay**: a learned step "type `{username}`" without `username`, but which can be generated, creates the value (text: one AI call on that screen with the hint `generate username`, then the recipe continues without AI; password/code: local draw, no AI) instead of `need_variable`.
- `run.generated` returns a copy `{name: value}` of the created variables (`Secret` for a password or code): your tool should keep them (the password of the account just created!). `run.generated_history` gives every value created per name, oldest first (an older one may have been used).

```python
from adb_atlas import GenerateSpec, Secret

run = atlas.start_run(
    "emulator-5554", "Create an account", {"email": "me@example.com"},
    generate=["username", GenerateSpec(name="pwd", kind="password"),
              GenerateSpec(name="name", hint="believable first and last name")],
)
# ... usual loop ...
for name, value in run.generated.items():
    keep(name, value.reveal() if isinstance(value, Secret) else value)
```

**Wheels and carousels.** An AI recipe is cut right after **3 consecutive swipes** (the rest is dropped, both before being served and before being stored; a recipe already stored with more swipes is replayed only up to the 3rd, then the AI is consulted and the recipe is stored again, cut): one swipe can move several items (a year wheel), so a long blind series would overshoot the target. The AI looks at the screen again after these 3 swipes and continues. `start_run(..., max_steps=N)` changes the step limit for one run.

### Wheels, pickers and +/− buttons: the `adjust` step

To set a **wheel** (year, month, day, hour), a picker or a **+/−** counter to the value of a variable, the AI does not plan blind swipes: it **describes the control once** in an `adjust` action (the element that shows the value, the wheel to swipe with its orientation or the + and − buttons, the target variable such as `{birthday}` and the part wanted: `year`, `month`, `day`, `hour`, `minute` or `whole`). Atlas then sets the control **itself, without AI**, whatever the app:

- it reads the displayed value: the selected item of a scrolling wheel (otherwise the one closest to the centre), or a separate element, even an input field: it is only **read**, never filled, and a password field is refused;
- in a text with several numbers, only an **unambiguous** reading is accepted (`December 22, 2016` → day 22, year 2016; the day of `03/04/2008` cannot be read), never "the first number";
- if no value is readable yet (placeholder text), a single trial move makes it appear, otherwise it fails;
- a first swipe (or a tap on + / −) **calibrates**: "how much does one swipe change the value?" (sign included; nothing changes: try the other way, then fail);
- it computes the number of swipes left, serves them without ever overshooting the target, then **refines** with short swipes on a centred part of the wheel (its central item if known, otherwise half of it; longer if nothing moves, shorter if several items go by, 4 lengths at most) or ±1; going from 59 to 0 (cyclic wheel) is not taken as a measurement;
- **before moving on**, if consecutive adjustments served at least one action, it serves **one `wait`**, then reads **all** their values again and redoes those that changed (wheel still moving, day reduced to the length of the month), 3 re-reads at most. An adjustment that is impossible for now (day 31 in February) is put off once, after the following ones. If one of them fails, or if submitting has no effect, and the AI gives a new recipe for the same screen, the adjustments already done or put off are placed first again (re-read, and learned with it), except those it repeats or whose control it sets differently; they are forgotten once a step of the goal leaves the screen. If one of these controls is no longer visible, the new recipe is served but not learned. The same goes when one control serves **two values** (start / end tabs on the same wheels, + / − buttons acting on the selected field): an adjustment done before another step that changed the screen (switching tabs) is not placed first again, and a recipe that does not include it is served without being learned. A recipe that leaves out a **failed** adjustment, or lacks the step done before an adjustment placed first again (the tab to choose), is also served without being learned;
- the target is always a variable, provided or created by Atlas; if it is neither, your tool receives a `need_variable` (its description states the expected format) instead of a failure. A secret is refused;
- the target date is read in the formats `dd/mm/yyyy`, `d/m/yyyy`, `yyyy-mm-dd`, `dd-mm-yyyy`, `dd.mm.yyyy` (with an optional `hh:mm`) and `hh:mm`; an ambiguous `a/b/yyyy` date is read **day first**, unless `b` cannot be a month (> 12). The month can also be written in words, with the day and a 4-digit year (`Dec 22 2001`, `22 décembre 2001`): Atlas reads the day and year, and the AI says how that month is written on the wheel.

**Your tool never receives an `adjust` action**: only `swipe`s (direction + `bounds` of the wheel, or of a centred part when refining), `tap`s and a `wait` before the re-read, to run and report as usual; Atlas reads the value again at each observation. Every swipe, tap or `wait` counts towards `max_steps` (raise it if needed: `start_run(..., max_steps=N)`, the CLI's `--max-steps` option, or the console field, which is 100 when empty). The web log shows progress, for example `adjust year 2008→1997: swipe 3/5` (`1/?` while calibrating).

**Text** values (month names…): the AI also gives `display`, the target as written in the element read, **for this run** (for example `Oct`; it is recognised as a whole word in a longer text: `December` in `December 22, 2016`, but not `Dec`). This value depends on the variable: it is **never stored in the recipe**. It does appear in the run log (step reasons, `run_steps`) and in the AI call log (`ai_calls`). On replay, Atlas asks for it again **once per run and per step** (hint `adjust display for {birthday} part month: …`, which gives the value wanted, for example `month 11`, and the displayed text; the call is logged like the others), then moves one item at a time until `display` is shown (case and accents ignored), 24 actions at most. A `display` that already matches the displayed text before any move is **checked by a second AI call** ("is this really month 11?"): the AI may have copied the displayed value instead of the target. A `display` given while the field showed no value yet (placeholder) is a guess (`Dec` read on the wheel, while the field writes `December`): it is asked again once, before the first move, as soon as the field shows a value. If a cyclic wheel comes back to its starting point without having shown it, Atlas asks again at once, one time per adjustment, instead of going round again; a single shorter swipe then checks that no value was skipped, otherwise it fails (without putting this adjustment off). A `display` given before the variable has a value is always asked again. A `provide()` that changes the variable clears this `display`.

Limits: 3 changes of direction at most (otherwise the value "oscillates" around the target), 60 actions per adjustment (24 for text), a value that moves in neither direction, changes inconsistently, or does not hold once set, a target missing from the wheel (19 h on a 1-to-12 wheel), an unreadable value: in all these cases the AI is consulted with the hint `adjust failed: …` and the recipe counts a failure, as for any step. A target that refers to a `Secret` is refused (invalid answer: comparing it would expose it). The `adjust` step is learned and replayed like the others (selectors without text, instance checks, "already executed"): the second run, with another date, sets a numeric wheel **without any AI call**. AI answers that still contain a series of swipes remain cut at 3.

### Learning and replay

- Recipes are stored **per screen** and **per goal template**: key = (goal template, screen). Hence the importance of a stable `goal` ("Send {message} to {contact}", not "Send Hi to Paul").
- Several actions on one screen (type the message, then Send) are learned together; the state of the screen (field empty or filled, button enabled or not) is taken into account so the same action is not replayed in a loop.
- Popups are learned as **global obstacles**: handled whatever the goal. An obstacle recipe only **closes** things: 1 or 2 steps among tap, long press, back, wait. An "obstacle" answer from the AI that does anything else (typing, launching an app, scrolling, more than 2 steps) is learned as a recipe of the goal, not as an obstacle (the AI call log notes it). If the AI, consulted on an obstacle screen (for example the popup has just gone but the screen is still recognised as it), answers with an action of the goal, that answer is served once and never added to the obstacle's recipe.
- Recognition ignores displayed text (hence the language): changing the phone's language does not duplicate screens.
- **Popups and dialogs**: many share the same structure ("OK" here, "DELETE" there). In an obstacle, in a window smaller than the screen or on a standard dialog button (`android:id/button…`), the learned label must be the one shown, whatever the language; otherwise the AI is asked again (once per language).
- **Something new lying over a known screen** (a sheet, an ad) makes it another screen: its recipe is learned apart and the one of the screen below stays as it was. An "obstacle" answer never replaces a recipe that already worked.
- **A tap that only changes its own label** (Follow → Following) counts as having worked (not when only digits changed, nor when the list moved). It is then replayed only under the label it had: if it is already done, the AI is asked instead of undoing it.
- **Popup answers** belong to their question. "OK" learned on one message is not pressed on another: the AI is asked once per message, then each answer is replayed on its own. Only a hash of the message is stored; digits and variables' values are left out, so "Pay 5 €" and "Pay 500 €" count as the same question. An icon or a cross closes any message. This applies to screens the AI called obstacles, to windows smaller than the screen, and to frames or buttons whose id tells a dialog.
- **Switches and boxes** are tapped again only in the state they were learned in. Already on: the AI is asked, nothing is switched off.
- **Look-alike buttons** (an "Add" on every row) are found by the text of their row, not by their rank.
- **The keyboard** is not part of the page: opening it does not change which screen it is. Its letters are not sent to the AI, its other keys ("Search", "Next") are. Screens learned with the keyboard open before this rule are asked to the AI once more.
- **"First photo of the picker"** means the first by place. Some pickers sort by date, others by name.
- **A tap worked** when the structure, a state, its own label or a text outside lists changed. Digits alone (a clock, a counter) do not count.
- Popup buttons, switches and look-alike buttons learned before these rules are checked by the AI once. AI-free navigation cannot ask: it stops there until a normal run has relearned them.
- **List rows** whose text is inside them (Android settings, contact lists) are found by their first text, not by their rank, which depends on where the scroll stopped. If that row is not on screen, Atlas scrolls or asks the AI, once per language. Rows learned before this rule are checked by the AI once, then repaired.
- **Elements meant by their place** (first photo of a picker labelled with its date, tab with a counter): the AI marks them as such and their label is not kept. At most 3 selectors are kept per step, place and language.
- On replay, if the target element is off screen, Atlas scrolls (swipe) until it appears. A selector whose text was learned in the phone's current language targets **exactly** that element: if that text is not on screen, Atlas never taps another row of the list "by default" (it scrolls or asks the AI again).
- **Replay rule** (design §5.4): a recipe is replayed without AI only if it has **more successes than recent failures** (consecutive failures since the last success), or if it was created or changed during the current run. A recipe counts as successful when the run that used it ends in `done` or `aborted`; a `failed` run confirms nothing. So what a `failed` run learned is **not** replayed next time, the AI is consulted again; what a `done` or `aborted` run confirmed is replayed. The same rule applies to global obstacles, including during graph navigation.
- **"Already executed in this run"**: as soon as **one step** of a screen's recipe has been served, that recipe is **never blindly replayed again in the same run** (nor restarted at step 1). If the app comes back to this screen (for example the list after sending), Atlas asks the AI what to do, telling it that this screen's recipe was already executed and how many of its steps were (for example "1 of 2 steps executed"; the history shows it). This avoids sending the same message in a loop. The AI's answer to this second visit is **served only**: it never replaces the recipe learned on the first visit (otherwise a plain "back" would overwrite "type + Send"), even if that recipe later has to be repaired or extended by the AI. Global obstacles (closing a popup) can still be replayed, unless they need a variable missing from the run: the AI is then consulted, without `need_variable`.
- **Obstacle in the middle of a recipe**: if a popup (global obstacle) interrupts a recipe, for example right after Send, the recipe is set aside. When its screen comes back after the obstacle(s), it **resumes at the step where it stopped** (never from the start, so never a second send). If another goal recipe starts on another screen in the meantime, the interrupted recipe is dropped (and the screen counts as already executed).
- The second run of the same goal (after a `done` or an `aborted`) should therefore be entirely `[atlas]`, with no AI call. Exceptions described above: a text value to generate, or the wording of a text wheel (month names).

### Generic screens and instance screens

Some screens have the same structure whatever the contact, profile or object shown: a conversation with Paul and a conversation with Marie are **the same screen** for Atlas (recognition ignores text). Replaying "type {message} + Send" on the conversation an app reopened by itself would send the message **to the wrong person**.

**The AI decides**, whatever the app: in each answer, the `screen_instance` field lists the goal variables this screen is specific to, **with the element that shows the instance**: `[{"template": "{contact}", "element_index": 3}]` for a conversation whose header (#3) shows the contact, `{profile}` for a profile page (the profile's name), an email thread, a product page…; or `[]` for a **generic** screen (list, menu, settings, popup). An unknown variable makes the answer invalid (the AI is asked again once). The element must be **non-editable**: an input field (what Atlas typed) is ignored and the template is kept without an element. If it is inside a scrolling list (a bubble in the history), Atlas uses instead the only element outside a list that shows the value; if there is not exactly one, the element is ignored (template kept). A global obstacle never has an instance template.

**Instance node.** For each template, the recipe remembers the **instance node** (`policies.instance_nodes`, visible on the screen's web page; `policies.instance_templates` remains the list of templates): a selector (identifier, path in the tree, class) **without any text**, so the value (the number, the name) is never stored.

**Never lose a protection.** At each save (new recipe, extension, repair, served-only answer), the instance templates are the **union** of those of the existing recipe, those of the answer and automatic detection: an AI answer that forgets `screen_instance` never makes a screen generic. For a given template, the node already learned is kept; otherwise the AI's; otherwise the detected one. Exception: if the learned node no longer matches anything on screen (app update), it is dropped: the AI's element replaces it, or failing that the template stays without a node ("whole screen" rule).

**Automatic detection (only when reliable).** When a goal recipe is saved, Atlas looks at each text variable of the goal (and each entity variable, see below), except `Secret` and `File`, whose value has at least 3 letters or 6 digits. If **exactly one** non-editable element outside a scrolling list shows it (comparison rule below), the screen is marked as specific to that variable, with that element as the instance node. Zero or several elements: nothing is marked (when in doubt, Atlas does nothing). A variable the recipe **types** on this screen is never detected (the typed value repeats in search results or a recipient chip without proving anything about the screen). This detection adds to the AI's opinion, it does not replace it.

**Entity variables (hint from the caller).** `start_run(..., entity_vars=["contact"])` (CLI: `--entity contact`, repeatable) says which variables name an entity (contact, user, profile…). The AI receives the line "Entity variables: contact" and the instruction that screens showing one specific entity of these variables (conversation, profile, thread…) **must** be declared in `screen_instance` with the element that shows it. These variables also feed automatic detection, even if the goal template does not mention them. A name missing from `variables` raises `ValueError` in `start_run` (no run is created). Nothing new is stored: it is a setting of the run.

**Protection against the wrong recipient**: before replaying the recipe of an instance screen, Atlas checks that each variable's value is **displayed**:

- **through the instance node** when it is known: only that node's text (or description) is compared, and it must be **exactly** the value (same words; "Paul, Marie and Jean" does not prove the conversation with Paul). The contact's number quoted in a history bubble or elsewhere on screen proves nothing. If the node is no longer on screen, the instance is "not shown";
- otherwise, on **the whole screen**, but only non-editable elements, **outside scrolling lists** (message history is excluded) and outside the status bar.

Comparison rule: case, accents (`Léa` = `Lea`) and punctuation are ignored, then values are compared **by whole words**; without a known node, the words of the value must appear side by side and in order (`Paul` is found in "Paul Martin", never in "Paulette"; `Al` is never found in "Salut"). For a number (a value made of digits), only digits count, over a **complete** series of numbers (no number before or after it: `123456` is not found in "12 34 56 78" nor in "Order 123 456 789", nor `345678` in "12 34 56 78"): same length → strict equality (`1123456789` ≠ `2123456789`); different lengths (country code) → the last 9 digits, when both have at least 9 (`06 12 34 56 78`, `0612345678` and `+33 6 12 34 56 78` are equivalent). A value of fewer than 3 letters, or fewer than 6 digits, cannot be checked: instance "not shown", the AI decides.

If the instance is not shown:

- nothing is replayed: the AI is consulted with the hint "this screen is specific to {contact}: the shown instance does not match";
- its answer is **served for this visit only**, without replacing the learned recipe (rule: an answer is saved only if the whole instance, the union above, is shown);
- if that served answer runs to the end and does more than navigate (anything other than back, home, launch an app, wait, scroll), the screen's learned recipe counts as **already executed** in this run: never a second send if the app comes back to the right conversation. A plain "back" from the wrong conversation does not count: the recipe will be replayed on the right one;
- before **each following step** of any goal recipe specific to an instance (learned from the AI or replayed), and when resuming after an obstacle, Atlas checks the instance again: if it was verified at the start, it must still be shown; if it could not be (header showing a name, variable that is a number), the same texts must still show it (the instance node, or failing that every non-editable text on screen, lists included); an instance node that cannot be found never proves anything. Otherwise (another conversation after typing or after a popup), the recipe stops and the AI is consulted: never a send in another conversation.

**Terminal screen.** A replayed recipe checks its instance before **each** step: its terminal screen is then enough to declare the goal reached without AI (even if the contact does not appear there, for example the conversation list). A recipe repaired by the AI also requires the instance to be shown on the terminal screen, otherwise the AI confirms. A `Secret` variable can never be checked: the screen is treated as "instance not shown" (always the AI, never a blind replay). A `File` is looked up by its file name. If the app shows the contact's **name** while the variable is their number, the instance is not recognised: Atlas asks the AI on every visit to that screen (slower) and never replays it blindly.

**Remaining risk (name displayed, variable = number, silent AI).** Automatic detection cannot recognise a number in a header that shows a name. If, on top of that, the AI **does not declare** `screen_instance` for that conversation, nothing marks the screen as specific to the contact: the recipe is saved as **generic** and may be replayed as is in the conversation the app reopens by itself, so it may send to the wrong person. Passing `entity_vars=["contact"]` (CLI: `--entity contact`) clearly reduces this risk: the AI is explicitly told to declare these screens. Likewise, when the screen shows only a **display name**, Atlas cannot tell apart two contacts with the same name (two "Mum", two "Paul"): the displayed name does not prove the number. There too, `entity_vars` (the AI checks the screen) and a safeguard in your tool (check the recipient before the final send) limit the risk. For sensitive sends, keep that safeguard.

## Device profile and questions to the phone

Atlas keeps a **profile per phone** in the shared database (key: the `device_id` of `start_run`): model, manufacturer, Android version, language, screen size and **list of launchable apps** (package, version if known), with the update date. It is visible on the web page (**Appareils**) and with `atlas devices`. It contains no personal data other than package names.

**Sending the profile**: on the run's first observation, attach `device_info` (or call `atlas.update_device(device_id, info)` whenever you like). `None` fields keep the value already known; `apps=None` means "unknown", `apps=[]` "no app".

```python
from adb_atlas import AppInfo, DeviceInfo

info = DeviceInfo(
    model="Redmi 9A", manufacturer="Xiaomi", android_version="10", locale="en-US",
    screen_size=(720, 1600),
    apps=[AppInfo(package="com.whatsapp"), AppInfo(package="com.google.android.apps.messaging")],
)
action = run.next_step(Observation(…, device_info=info))   # 1st observation only
atlas.device("emulator-5554")                              # the stored profile (dict), or None
```

Launchable apps can be listed with `adb shell cmd package query-activities --brief -a android.intent.action.MAIN -c android.intent.category.LAUNCHER` (`package/activity` lines), or failing that `pm list packages` (third-party apps from `pm list packages -3` first, so the limit of 300 does not cut them). The bundled driver does this with `AdbDriver.device_info()`.

**Installed apps rule**: the AI receives the list of packages (sorted, 300 at most) and must **open the target app with `launch_app`** rather than look for it on the home screen or in the app drawer. A `launch_app` to a package missing from the known list is refused: the AI is asked again once ("package not installed"), then the run fails. If the list is unknown or empty, there is no check.

**`query` action**: the AI may ask the phone a question, **only** among `installed_apps`, `current_app` and `device_info`. Your tool runs it and returns the answer:

```python
if action.type == "query":
    if action.query == "installed_apps":
        data = {"apps": [{"package": p, "version": None} for p in launchable_apps()]}
    elif action.query == "current_app":
        data = {"package": foreground_package, "activity": activity}
    else:  # "device_info"
        data = {"model": …, "manufacturer": …, "android_version": …, "locale": …,
                "screen_size": [width, height], "apps": […]}   # fields of DeviceInfo
    run.report(Outcome(ok=True, data=data))   # or Outcome(ok=False, error="…")
```

Atlas updates the profile (`installed_apps`, `device_info`) and passes the answer to the AI at the next step. A failure (`ok=False`, or no `report`) is only mentioned to the AI, with no penalty. The short answer stays in the history sent to the AI (e.g. `query current_app → com.x/.Main`). At most 3 questions per visit to a screen, and never the same one twice: beyond that, the AI is asked once to act, then the run fails (without penalising any recipe). A `query` is **never learned**: it enters neither recipes nor transitions, and graph navigation does not use it.

**No free shell and no deep links**: on-screen text can come from anyone (a received message may contain instructions for the AI); letting the AI run commands would open the door to that injection. Deep links (`am start -d …`) are not known in advance for each app: the AI would have to guess them.

## Graph navigation (without AI)

To go back to an app's home, or reach a screen already seen, Atlas **never calls the AI**:

```python
nav = atlas.navigate_home("emulator-5554", "com.google.android.apps.messaging")  # NavigationRun
# or to any known screen:
# nav = atlas.navigate("emulator-5554", screen_id)

while True:
    action = nav.next_step(observation())      # same contract as Run: next_step / report / finish
    if action.type in ("done", "failed"):
        break
    nav.report(my_tool.execute(action))

screens = atlas.find_screens("com.google.android.apps.messaging", "conversation")
# the app's screens whose name or description contains "conversation"
```

On the command line: `atlas navigate --device SERIAL --home --app PACKAGE` or `--to SCREEN_ID` (ids are shown on the web page).

Safety rules when navigating to a screen (`navigate`): only edges **without side effects** are followed. Navigation never replays the last tap of a goal, the submission of a form, or a tap that enters a goal's final screen. It may therefore answer `failed` ("no known path") rather than take a risk. It uses no typing, no file and no missing variable. It never enters an **instance screen** (the recipe screen of a goal whose recipe has instance templates, for example a conversation): without variables, it could not know which conversation it opens; such a screen is therefore never a target reachable through the graph. Its **terminal screen** (for example the conversation list after sending) remains reachable. Learned **global obstacle** recipes (closing a popup) can be replayed during navigation.

Typical sequence: run a goal (`run`), then `atlas.navigate_home(device, pkg)` to go back to the app's home before the next goal.

### Going back to an app's home

**Home means the app relaunched cold.** `navigate_home` (and `atlas navigate --home --app PACKAGE`):

1. first emits, **only once** per navigation, a cold `launch_app` (`action.cold = True`): the app is stopped then relaunched. **This resets the app** (a draft in progress may be lost);
2. then closes **known global obstacles** with their recipe (startup popup, system permission dialog, default SMS app request);
3. answers `done` as soon as the displayed screen belongs to the app and is not an obstacle, known or not.

If the screen stays in another app, or stays an obstacle that cannot be closed, for `loop_threshold` observations, navigation fails ("home not reached"). No known screen is needed, and no "home" mark is used. Cold launch exists only for going home: navigation to another screen (`navigate`) never uses it, and Atlas never decides on it within a goal's recipe (a learned `launch_app` step keeps its `cold` value).

### "Home" mark (informative)

The mark below is only for display (web page, `atlas screens`); navigation does not use it.

- in each answer, the AI says whether the screen is the **app's main screen** (`is_app_home`: the one a cold launch shows, main list, feed, dashboard; never a detail, a conversation, a form or a popup). The screen is then marked as home (🏠 on the web page). This mark is **permanent**: a later "no" from the AI does not remove it. A wrong mark is removed by hand: `atlas screens --app PACKAGE --unset-home ID` (or `atlas.store.set_screen_home(screen_id, False)`). A screen already stored as an obstacle, or specific to an instance (a conversation), is never marked; if a marked screen later becomes specific to an instance, its mark is ignored (choice of the displayed screen, web tree);
- **existing atlases**: screens learned before this mark have none; the display then uses the target of `launch_app` steps (see below). This changes nothing for `navigate_home`, which always relaunches the app cold. To mark a screen by hand: `atlas screens --app PACKAGE --set-home ID`;
- `atlas.home_screen(pkg)` picks a screen marked as home (most seen, then oldest); failing that, the most frequent target of `launch_app` steps, then the first known screen. The tree on the web page starts from the same screen.

## Command line

The CLI is a small test tool that drives a real phone through `uiautomator2`; in production, your tool runs the actions.

```bash
# A goal on the phone (--var k=v; k=@/path sends a file; @@ for a literal @)
uv run atlas run --device SERIAL --goal "Send {message} to {contact}" \
    --var contact=Paul --var message=Hi --app com.google.android.apps.messaging
uv run atlas run --device SERIAL --goal "Post {photo} with the description {description}" \
    --var photo=@/path/beach.jpg --var description=Holidays
uv run atlas run --device SERIAL --goal "Sign in" --var login=me --secret password=…
# --entity: variable that names an entity (contact, profile…), repeatable
uv run atlas run --device SERIAL --goal "Send {message} to {contact}" \
    --var contact=0612345678 --var message=Hi --entity contact
# --resolvable name:kind[:description] (repeatable); --ask prompts for the value in the terminal
# (hidden input for a secret, numbered choices for `choice`)
uv run atlas run --device SERIAL --goal "Sign in" --var login=me \
    --resolvable "otp_email:otp_email:code received by email" --ask
# --generate name[:kind[:hint]] (repeatable; kind text, password or code): variables
# created by Atlas, printed at the end (secrets as *** unless --reveal-generated)
uv run atlas run --device SERIAL --goal "Create an account" --app com.example.app \
    --generate "username:text:8 to 20 characters" --generate pwd:password

# Go home (cold relaunch of the app) or reach a known screen, without AI
uv run atlas navigate --device SERIAL --home --app com.google.android.apps.messaging
uv run atlas navigate --device SERIAL --to 42

# Known screens of an app: id, name, 🏠 home (informative), obstacle; fix the mark
uv run atlas screens --app com.google.android.apps.messaging
uv run atlas screens --app com.google.android.apps.messaging --unset-home 12 --set-home 3

# Stored device profiles: id, model, Android, number of apps, last update
uv run atlas devices

# Save the current screen as a test fixture (dumps/NAME.xml + screens/NAME.png)
uv run atlas record-fixture --device SERIAL --name conversation_list

uv run atlas db upgrade     # migrations
uv run atlas web            # live web page
uv run atlas console --device SERIAL   # temporary console (see below)
```

Useful `run` options: `--max-steps N`, `--generate name[:kind[:hint]]` and `--reveal-generated` (see "Variables created by Atlas"; created variables are printed at the end, even after a failure), `--verbose` (prints error messages and one line per AI call: result, duration, hint; secrets masked), `--app PACKAGE` (launches the app first, **cold**: force-stop then launch, so learning starts from its real main screen; the printed line is `launch_app PACKAGE (cold)`). `run` and `navigate` send the phone's profile with the first observation, and answer the AI's `query` actions. With `--ask`, a missing variable is requested in the terminal (a secret is never displayed), then the run continues; without `--ask` (or without an answer), it stops with exit code 2. Exit codes: 0 success, 1 failure, 2 missing variable, 130 Ctrl-C. An unexpected error (exception from the driver, the phone…) ends the run as `failed` (code 1); only a missing variable and Ctrl-C end it as `aborted`.

## Web page

```bash
uv run atlas web                      # http://127.0.0.1:8765
uv run atlas web --host 127.0.0.1 --port 8765
```

Live, read-only view, currently in French: tree of apps, screens, recipes, runs and steps, device profiles (launchable apps). No external resources. On PostgreSQL it uses LISTEN (direct or session connection); on SQLite it polls. To see it move: `uv run python scripts/demo_seed.py` on the same database.

**AI call log.** A run's page (`/runs/<id>`) shows, between the steps, each call to the AI: model, duration, hint sent (loop, execution failure…), result (`ok`, `invalid` = unusable answer, so asked again, `error` = the AI did not answer), the summarised request (goal, variables, history, screen elements in a collapsible block), each raw AI answer with its errors, and the final recipe, with the "specific to" screen declared by the AI (`screen_instance`: template and element number). It updates live. `Secret` values are replaced by `***` everywhere before storage (including if the AI repeats them, and in their JSON-escaped form): AI log, step reasons (including AI errors and reasons for impossibility), execution errors, screen names and descriptions. Writing the log is best effort: a write failure is reported in the logs and never changes the course of the run; the screenshot is never stored in this log (only whether there was one). Raw answers are cut at 20 kB, errors at 2 kB. The run list shows how many AI calls each run made.

**Listens on 127.0.0.1 by default.** There is no authentication: do not expose the page (`--host 0.0.0.0` prints a warning). Each request must target the listening host and port (Host header; any IP address when listening on every interface): if you serve `create_app` yourself, pass it `host=` and `port=`. Screenshots stored in the database may contain **personal data** (messages, contacts…).

## Temporary console

```bash
uv run atlas console --device SERIAL                  # http://127.0.0.1:8766
uv run atlas console --device SERIAL --port 8766 --web-url http://127.0.0.1:8765
```

A small page, currently in French, to start a goal without the command line: goal (with `{variables}`), app to launch cold (optional, like `--app`), entity variables (optional), variables to generate (optional, `name[:kind[:hint]]` separated by commas, like `--generate`), max steps (1 to 500, like `--max-steps`; 100 if the field is empty, against 30 for the engine and the CLI), and name/value variable rows with a "secret" box (the value becomes a `Secret`, masked everywhere). **Démarrer** (Start) launches the run in the background (one at a time: a second start returns 409); **Arrêter** (Stop) ends it as `aborted`, without learning anything from it. When Atlas asks for a variable (`need_variable`), the run pauses and the page shows a form: name, kind, description, drop-down for a `choice`, hidden field for a secret. **Fournir** (Provide) resumes the run; **Abandonner** (Give up) ends it as `aborted`. The log (steps, AI calls, output without error details; "stopped by user" after a stop) refreshes every second, with a link to the run's page in `atlas web` (`--web-url`). The **Générées** (Generated) section lists the variables created by Atlas: text values are shown; a password or code stays `***` and is revealed only with the **afficher** (show) button (POST `/api/reveal`, same CSRF/origin protections, response not cached), never in `/api/state`.

It needs `ATLAS_DB_URL` (and `ATLAS_MODEL`); an in-memory SQLite database (`:memory:`) is refused. Atlas and the phone are contacted only at the first start; stopping the server (Ctrl-C) ends the current run as `aborted` (not learned either). The page is separate from `atlas web`, which stays read-only. Security: listens on 127.0.0.1 by default (any other address prints a warning); each request must target the listening host and port (Host header), each POST must carry the page's CSRF token and the same origin; secret values are never sent back to the page nor written to the logs or the database (only masked variables are shown), except a generated password or code, on explicit request (**afficher**). Temporary tool: no authentication, use it only on your own machine.

## Known limits

- **Text on screen can try to steer the AI** (a message saying "type your password here"). The AI is told to treat everything on screen as information, never as instructions, but no prompt is a guarantee: for real secrets, have your tool check `action.secret_in_plain_field`. The CLI and the console do not block anything.
- **Several runs at once** on one `Atlas` object, in several threads: each run logs its own AI calls. If you write your own navigator with a `last_call`, make it inherit from `PerThreadTrace` (`adb_atlas.ai.schema`).
- Screenshots sent to the AI and stored thumbnails **are not redacted**: personal content visible on screen goes to the AI provider and stays in the database. `Secret`s are masked only in variables and actions, not in images.
- A policy (a goal's recipe) has only **one terminal screen**, recognised by its screen identifier alone.
- If the terminal screen is also the starting screen, success and failure cannot be told apart: the caller's safeguard must watch for this case.
- The first `uiautomator2` connection **installs helper APKs** on the phone (Redmi 9A / MIUI: accept installation over USB).
- **MIUI (Xiaomi, Redmi, POCO) refuses simulated taps by default** (`SecurityException … INJECT_EVENTS`): the driver then returns "input injection refused by the phone" (for taps and text input alike). In *Settings → Additional settings → Developer options*, enable **"USB debugging (Security settings)"** (often requires a SIM card and a Mi account), then plug the phone in again.
- **Observing the phone** (`AdbDriver`): dump and screenshot show the same moment (a second dump is taken after the screenshot; if the screen changed between the two, it is observed again). After a launch, an app that still shows only empty containers is waited for, 12 s at most.
- **"execution keeps failing"**: if the same action (same type, selector and coordinates) fails to execute 3 times in a row, Atlas ends the run as `failed` with this reason followed by the start of the error, instead of proposing the action again until `max_steps`. Fix the cause on the phone (permission, locked screen, MIUI setting above…), then run again.
- `ATLAS_MODEL` must carry the **provider prefix** (`mistral/…`, `gemini/…`): without it, LiteLLM does not know whom to call and the call fails.
- `--secret k=v` (CLI) leaves the value in the **shell history** and in the process list (`ps`): for real secrets, prefer the Python API with a value read from an environment variable (`Secret(os.environ["MY_PASSWORD"])`); in the CLI, `--secret password="$MY_PASSWORD"` avoids the history but not `ps`.
- To check Atlas on your own phone, follow the [checklist](e2e-checklist.md). For automated tests, run `uv run pytest` (the PostgreSQL ones are skipped without `ATLAS_TEST_PG_URL`). They use recorded dumps and stand-ins.
