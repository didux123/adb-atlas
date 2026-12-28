<p align="center"><img src="https://raw.githubusercontent.com/didux123/adb-atlas/main/docs/assets/hero-en.png" alt="ADB Atlas: a map of an app's screens, with one learned path highlighted from the home feed to a published post" width="100%"></p>

<h1 align="center">ADB Atlas: Android automation with any LLM</h1>

<p align="center"><b>English</b> · <a href="https://github.com/didux123/adb-atlas/blob/main/README.fr.md">Français</a></p>

<p align="center">
  <img src="https://img.shields.io/badge/python-3.12+-3776ab?logo=python&logoColor=white" alt="Python 3.12+">
  <img src="https://img.shields.io/badge/android-UI%20Automator-3ddc84?logo=android&logoColor=white" alt="Android, UI Automator">
</p>

<p align="center"><img src="https://raw.githubusercontent.com/didux123/adb-atlas/main/docs/assets/llms-en.svg" alt="Works with any LLM: Mistral, Gemini, OpenAI, Claude, Ollama, DeepSeek, Qwen, Grok, Groq, OpenRouter" width="100%"></p>

ADB Atlas is an **LLM-agnostic** Python library, an AI agent brain for Android apps driven over ADB and UI Automator. It tells your automation **what to do next**. You give it a goal in plain words and the current screen. It answers with one action: tap here, type this, swipe up.

The first time it meets a screen, it asks an AI. When the action works, it remembers it. The next run follows the learned path **without calling the AI**, on every phone that shares the same database.

- **No scripts to write per app.** You describe the goal, not the buttons.
- **Cheaper and faster with use.** Known screens cost no tokens.
- **Any LLM, cloud or local.** Switch with one setting; what was learned stays valid.
- **Works across languages.** Screens are recognised by their structure, not by the text on them.

<p align="center"><img src="https://raw.githubusercontent.com/didux123/adb-atlas/main/docs/assets/demo.gif" alt="Two real runs side by side. First run: 17.4 seconds and 4 AI calls to send a message. Second run, another contact and message: 6.9 seconds and 0 AI calls." width="100%"></p>

## How it works

<p align="center"><img src="https://raw.githubusercontent.com/didux123/adb-atlas/main/docs/assets/how-it-works-en.svg" alt="Your tool sends the screen. If Atlas knows it, it replays the learned recipe; if not, it asks the AI. Your tool runs the action, and Atlas remembers what worked, until the goal is done." width="100%"></p>

Atlas never touches the phone itself. Your tool stays in control of every action, and can refuse any of them.

## Try it in two minutes, without a phone or an AI key

You need [uv](https://docs.astral.sh/uv/). This plays the same goal on two simulated phones: the first learns, the second replays.

```bash
git clone https://github.com/didux123/adb-atlas && cd adb-atlas
uv sync
export ATLAS_DB_URL=sqlite:////tmp/atlas-demo.db
uv run atlas db upgrade
uv run python scripts/demo_seed.py
uv run atlas web          # then open http://127.0.0.1:8765
```

## Run it on a real phone

Turn on USB debugging, plug the phone in, then start PostgreSQL and choose a model:

```bash
docker compose up -d db
export ATLAS_DB_URL=postgresql+psycopg://atlas:atlas@localhost:54329/atlas
export ATLAS_MODEL=mistral/mistral-large-latest
export MISTRAL_API_KEY=...
uv run atlas db upgrade

uv run atlas run --device SERIAL --app com.google.android.apps.messaging \
    --goal "Send {message} to {contact}" --var message="See you at 8!" --var contact=Paul
```

`adb devices` gives you the `SERIAL`. This really sends the message. Run it a second time: actions marked `[ai]` become `[atlas]`.

> [!NOTE]
> The first connection installs the small `uiautomator2` helper on the phone. On Xiaomi, Redmi and POCO phones, also enable *USB debugging (Security settings)* in the developer options, otherwise taps are refused.

## Choose your LLM

Set the model and that provider's key. Nothing else changes.

```bash
export ATLAS_MODEL=mistral/mistral-large-latest      MISTRAL_API_KEY=...
export ATLAS_MODEL=gemini/gemini-2.5-flash           GEMINI_API_KEY=...
export ATLAS_MODEL=openai/gpt-4o                     OPENAI_API_KEY=...
export ATLAS_MODEL=anthropic/claude-sonnet-5-6       ANTHROPIC_API_KEY=...
export ATLAS_MODEL=ollama/llama3.2-vision            OLLAMA_API_BASE=http://localhost:11434
```

Fallback chain: several models separated by commas. The first one that
answers is kept; a provider that goes down (auth, quota, 5xx, network)
advances to the next one, and the working model stays in use for the
following steps.

```bash
export ATLAS_MODEL=mistral/mistral-5-flash,gemini/gemini-2.5-flash
```

Atlas talks to models through [LiteLLM](https://docs.litellm.ai/docs/providers), so any provider it supports can be used the same way. Real-phone testing so far was done with Mistral; reports about other models are welcome. If your model cannot read images, set `ATLAS_VISION=0`.

## Use it in your own tool

```bash
uv add adb-atlas
uv run atlas db upgrade      # once, with ATLAS_DB_URL set: creates the tables
```

```python
from adb_atlas import Atlas
from adb_atlas.drivers.adb import AdbDriver

atlas = Atlas.from_env()
phone = AdbDriver("SERIAL")            # or your own code: observe() and execute()

run = atlas.start_run(
    device_id="SERIAL",
    goal="Send {message} to {contact}",   # keep this text the same between runs
    variables={"message": "See you at 8!", "contact": "Paul"},
)

while True:
    action = run.next_step(phone.observe())
    if action.type in ("done", "failed"):
        break
    if action.type == "need_variable":    # Atlas is missing something, e.g. a code
        run.provide({action.missing.name: input(action.missing.description)})
        continue
    run.report(phone.execute(action))
```

Atlas decides when the goal is reached. Your tool only loops until `done` or `failed`.

## See what it learned

The live page shows the map of each app, every run, and each question asked to the AI. Below, the second phone reuses what the first one learned: **0 AI calls**.

<p align="center"><img src="https://raw.githubusercontent.com/didux123/adb-atlas/main/docs/assets/web-runs.png" alt="Run list: three goals learned on phone-1 with 4 to 5 AI calls each, then the first one replayed on phone-2 with 0 AI calls" width="90%"></p>
<p align="center"><img src="https://raw.githubusercontent.com/didux123/adb-atlas/main/docs/assets/web-atlas.png" alt="Screen tree of the demo app, from the home feed down to the final screen of each goal" width="60%"></p>

<sub>Screens on this page come from a fictional app and a scripted AI. The web page is in French for now.</sub>

## What else it handles

| | |
|---|---|
| **Popups** | Recognises them as obstacles, closes them and carries on. |
| **Missing information** | Asks your tool for an email code, a password or a choice, then resumes. |
| **Created values** | Can make up a username, a password or a code for a sign-up form. |
| **Files** | Has your tool push a photo or a file to the phone, then picks it. |
| **Navigation** | Goes to any known screen through the map, with no AI. |
| **Several phones** | One shared atlas: what one phone learns, all of them know. |
| **Date wheels** | Sets them by measuring, not by guessing. |

<p align="center"><img src="https://raw.githubusercontent.com/didux123/adb-atlas/main/docs/assets/wheel-en.svg" alt="Setting a year wheel: try one swipe, compute how many remain, then read every wheel again" width="100%"></p>

## Is it for you?

- **You automate or test Android apps** and are tired of scripts that break when a button moves.
- **You already use an AI agent on a phone** and pay for the same decisions at every run. Atlas asks once, then replays.
- **You run several phones** and want them to share what each one learns.

It is not a full device farm or a test framework: it decides, your tool acts. It works on real phones and emulators, with no root and nothing to add to the app.

## Before you use it

- **Atlas does not judge whether an action is risky.** If your tool must not send, pay or delete without approval, block that action on your side and call `run.finish("aborted")`.
- **Screenshots are not redacted.** What is visible on the phone goes to your AI provider and stays in your database. Use `ATLAS_VISION=0` to stop sending images to the AI; the text on the screen is still sent.
- **Values passed as `Secret`** are never sent to the AI as variables, and are masked in the database and logs. They can still appear on a screen that shows them.
- **The web page has no login.** It listens on `127.0.0.1`; keep it that way.
- Only automate apps and accounts you are allowed to, within their terms of use.

## Documentation

- [Full reference](https://github.com/didux123/adb-atlas/blob/main/docs/reference.md): every action, option and limit
- [Design notes](https://github.com/didux123/adb-atlas/blob/main/docs/superpowers/specs/2026-12-21-adb-atlas-design.md) (in French)
- [Checklist for testing on your phone](https://github.com/didux123/adb-atlas/blob/main/docs/e2e-checklist.md)

## Development

```bash
uv sync
uv run pytest
uv run ruff check .
```

Tests need neither a phone nor an AI key. The PostgreSQL ones are skipped unless `ATLAS_TEST_PG_URL` is set.

[`lab/`](https://github.com/didux123/adb-atlas/blob/main/lab/README.md) holds a small Android app with the situations met in real apps (popups, lists, switches, forms, menus, photo picker). It checks on an emulator what Atlas really touches.

## License

[MIT](https://github.com/didux123/adb-atlas/blob/main/LICENSE)

Product names and logos belong to their owners and only show compatibility. Logos from [lobe-icons](https://github.com/lobehub/lobe-icons) (MIT).
