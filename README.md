# ADB Atlas

Cerveau de navigation Android pour outils pilotés par ADB : reconnaît les écrans, apprend les chemins, consulte une IA (agnostique) sur les écrans inconnus.

Conception : [docs/superpowers/specs/2026-12-21-adb-atlas-design.md](docs/superpowers/specs/2026-12-21-adb-atlas-design.md)

## Web viewer

`ATLAS_DB_URL=… uv run atlas web` serves a live, read-only view of the atlas on
http://127.0.0.1:8765 (apps tree, screens, runs). No external assets. On PostgreSQL it needs a
direct or session connection (LISTEN); on SQLite it polls. To watch it update, run
`uv run python scripts/demo_seed.py` against the same database.
