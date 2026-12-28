# Atlas Lab

A small Android app with one screen per situation met in real apps, and a script that makes Atlas learn it, replay it, then face a changed version (list in another order, switch already on, same popup with another question).

The app logs what is really touched. The verdict comes from there, never from what Atlas says.

You need the Android SDK, a JDK, an emulator or a phone, and a model with its key.

```bash
lab/build.sh                                  # no Gradle
adb -s emulator-5554 install -r lab/build/lab.apk
export ATLAS_MODEL=mistral/mistral-large-latest MISTRAL_API_KEY=...
uv run python lab/run.py emulator-5554        # every case
uv run python lab/run.py emulator-5554 switch products
```

Each line gives the verdict, the number of AI calls and the time. A failure also shows what was expected, what was touched, and Atlas's log. Models vary: a first visit can take another valid path.

It uses its own database (`lab/lab-SERIAL.db`). The `photo` case adds two made up pictures to the device and removes them at the end.

The `settings_*` cases are a long menu whose pages look alike. `settings_all` asks for several settings in one goal: it is a known limit and fails today (the AI stops after the first setting, or forgets which pages it already opened). The small ones pass or not depending on the model: "Data saver" is a tempting wrong answer.
