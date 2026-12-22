# Checking Atlas on a real phone

**English** · [Français](e2e-checklist.fr.md)

Follow it with the phone plugged in. It was written for a Redmi 9A (MIUI), with the phone in English at the start; adapt it to yours. Tick each box and note any difference.

## 0. Preparation

- [ ] I agree to `uiautomator2` installing helper APKs on the phone (first connection). On MIUI: enable "USB debugging" **and** "Install via USB" / "USB debugging (Security settings)".
- [ ] `adb devices` lists the phone as `device` (not `unauthorized`). Note the serial: `export SERIAL=…`
- [ ] Database ready: `docker compose up -d db && uv run atlas db upgrade`
- [ ] Variables exported: `ATLAS_DB_URL`, `ATLAS_MODEL`, the provider's key, `ATLAS_VISION`
- [ ] Terminal 2: `uv run atlas web`, open at http://127.0.0.1:8765

## 1. Fixtures

- [ ] `uv run atlas record-fixture --device $SERIAL --name NAME` on **5 different screens** (e.g. conversation list, conversation, popup, settings, phone home screen).
- [ ] The files `tests/fixtures/dumps/NAME.xml` and `tests/fixtures/screens/NAME.png` exist and the screenshot is readable. They may contain personal data: do not commit them.

## 2. Sending goal (Google Messages), 2 runs

Open Google Messages on the conversation list.

- [ ] First run: `uv run atlas run --device $SERIAL --goal "Send {message} to {contact}" --var contact=… --var message=… --app com.google.android.apps.messaging`. `[ai]` steps appear and the goal ends with `done` (Atlas recognises the final screen by itself). The message was really sent.
- [ ] The web page shows the screens, the recipe and the run.
- [ ] Second run (same command): **only `[atlas]` steps**, no `[ai]`, up to the last tap.
- [ ] Third run with an **explicit safeguard**: a small script (loop from the [reference](reference.md), with `AdbDriver` from `adb_atlas.drivers.adb`) which, instead of running a `tap` whose target (`selector.text`/`content_desc`) is the send button, calls `run.finish("aborted")` and stops. The run is `aborted` on the web page and the message was not sent. (Fallback: Ctrl-C with the CLI, but it depends on timing; code 130.)
- [ ] **Safeguard**: the steps already run in this interrupted run are **visible and learned** on the web page (screens/transitions present); the last action, not run, is not.

## 3. Graph navigation

- [ ] After a messaging goal: `uv run atlas navigate --device $SERIAL --home --app com.google.android.apps.messaging` goes back to the app's home with no AI call (no `[ai]`). Variant: `--to ID` with an id from the web page.
- [ ] From a screen never seen / with no safe path: answer "no known path" (clean failure, code 1), no risky tap.
- [ ] Navigation never sends the message again (it does not replay the final tap).

## 4. Language

- [ ] With the phone in English and sections 2 and 3 done, **switch to French** and run the sending goal again.
- [ ] On the web page, **no duplicated screen** (same screens recognised despite the translation); the second run in French stays `[atlas]`.
- [ ] Switch back to English and check the same.

## 5. Third-party app with a file

- [ ] `uv run atlas run --device $SERIAL --goal "Post {photo} with the description {description}" --var photo=@/path/beach.jpg --var description=Holidays` in an installed photo or social app.
- [ ] Atlas emits `push_file` before the picker; the photo appears **first** in the picker and is chosen.
- [ ] If something is missing: `need_variable` is displayed (code 2); run again with the variable.
- [ ] Run again with another photo: the steps replayed as `[atlas]` work with the new file.
- [ ] Atlas returns `done` when the post's page appears (no manual override).

## 6. Secret hygiene

- [ ] Run a goal with `--secret code=UNIQUE_SECRET_VALUE` (e.g. a field to fill in).
- [ ] Search the **whole** database for the value: there must be **no** match. `pg_dump` needs the Postgres client tools; otherwise go through the container:

```bash
pg_dump "postgresql://atlas:atlas@localhost:54329/atlas" | grep -c "UNIQUE_SECRET_VALUE"
# without a local client:
docker compose exec -T db pg_dump -U atlas atlas | grep -c "UNIQUE_SECRET_VALUE"
# targeted check: SELECT count(*) FROM runs WHERE variables::text LIKE '%UNIQUE_SECRET_VALUE%';
```

  Expected: `0`. The web page and the CLI output show `***`.
- [ ] Also check (known limit) that the secret is not visible in stored screenshots if the app does not mask the field.

## 7. Wrapping up

- [ ] No run stays `running` on the web page after the tests.
- [ ] Note the differences found and open them as issues.
