<p align="center"><img src="docs/assets/hero-fr.png" alt="ADB Atlas : la carte des écrans d'une app, avec un chemin appris mis en avant, de l'accueil au post publié" width="100%"></p>

<h1 align="center">ADB Atlas : automatiser Android avec n'importe quel LLM</h1>

<p align="center"><a href="README.md">English</a> · <b>Français</b></p>

<p align="center">
  <img src="https://img.shields.io/badge/python-3.12+-3776ab?logo=python&logoColor=white" alt="Python 3.12+">
  <img src="https://img.shields.io/badge/android-UI%20Automator-3ddc84?logo=android&logoColor=white" alt="Android, UI Automator">
</p>

<p align="center"><img src="docs/assets/llms-fr.svg" alt="Fonctionne avec le LLM de votre choix: Mistral, Gemini, OpenAI, Claude, Ollama, DeepSeek, Qwen, Grok, Groq, OpenRouter" width="100%"></p>

ADB Atlas est une librairie Python, **indépendante du LLM**, qui dit à votre automatisation Android **quoi faire ensuite**. Vous lui donnez un but en langage courant et l'écran actuel. Elle répond par une action : taper ici, écrire ceci, glisser vers le haut.

La première fois qu'elle voit un écran, elle demande à une IA. Quand l'action marche, elle la retient. L'exécution suivante reprend le chemin appris **sans appeler l'IA**, sur tous les téléphones qui partagent la même base.

- **Aucun script à écrire par app.** Vous décrivez le but, pas les boutons.
- **Moins cher et plus rapide à l'usage.** Un écran connu ne coûte aucun token.
- **N'importe quel LLM, en ligne ou local.** Un seul réglage pour en changer ; ce qui est appris reste valable.
- **Indépendant de la langue.** Les écrans sont reconnus à leur structure, pas au texte affiché.

<p align="center"><img src="docs/assets/demo.gif" alt="Deux vraies exécutions côte à côte. La première : 17,4 secondes et 4 appels à l'IA pour envoyer un message. La seconde, autre contact et autre message : 6,9 secondes et 0 appel à l'IA." width="100%"></p>

## Comment ça marche

<p align="center"><img src="docs/assets/how-it-works-fr.svg" alt="Votre outil envoie l'écran. Si Atlas le connaît, il rejoue la recette apprise ; sinon, il demande à l'IA. Votre outil exécute l'action et Atlas retient ce qui a marché, jusqu'à ce que le but soit atteint." width="100%"></p>

Atlas ne touche jamais au téléphone lui-même. Votre outil garde la main sur chaque action et peut la refuser.

## Essayer en deux minutes, sans téléphone ni clé d'IA

Il vous faut [uv](https://docs.astral.sh/uv/). La démo joue le même but sur deux téléphones simulés : le premier apprend, le second rejoue.

```bash
git clone https://github.com/didux123/adb-atlas && cd adb-atlas
uv sync
export ATLAS_DB_URL=sqlite:////tmp/atlas-demo.db
uv run atlas db upgrade
uv run python scripts/demo_seed.py
uv run atlas web          # puis ouvrir http://127.0.0.1:8765
```

## Lancer sur un vrai téléphone

Activez le débogage USB, branchez le téléphone, puis démarrez PostgreSQL et choisissez un modèle :

```bash
docker compose up -d db
export ATLAS_DB_URL=postgresql+psycopg://atlas:atlas@localhost:54329/atlas
export ATLAS_MODEL=mistral/mistral-large-latest
export MISTRAL_API_KEY=...
uv run atlas db upgrade

uv run atlas run --device SERIAL --app com.google.android.apps.messaging \
    --goal "Envoyer {message} à {contact}" --var message="On se voit à 20 h" --var contact=Paul
```

`adb devices` donne le `SERIAL`. Le message est vraiment envoyé. Relancez une seconde fois : les actions marquées `[ai]` passent à `[atlas]`.

> [!NOTE]
> La première connexion installe la petite app d'assistance `uiautomator2` sur le téléphone. Sur Xiaomi, Redmi et POCO, activez aussi *Débogage USB (paramètres de sécurité)* dans les options pour les développeurs, sinon les appuis sont refusés.

## Choisir son LLM

Indiquez le modèle et la clé de son fournisseur. Rien d'autre ne change.

```bash
export ATLAS_MODEL=mistral/mistral-large-latest      MISTRAL_API_KEY=...
export ATLAS_MODEL=gemini/gemini-2.5-flash           GEMINI_API_KEY=...
export ATLAS_MODEL=openai/gpt-4o                     OPENAI_API_KEY=...
export ATLAS_MODEL=anthropic/claude-sonnet-5-6       ANTHROPIC_API_KEY=...
export ATLAS_MODEL=ollama/llama3.2-vision            OLLAMA_API_BASE=http://localhost:11434

Chaîne de repli : plusieurs modèles séparés par des virgules. Le premier
qui répond est conservé ; un fournisseur tombé (auth, quota, 5xx, réseau)
fait avancer vers le suivant, et le modèle qui marche reste utilisé pour
les pas suivants.

```bash
export ATLAS_MODEL=mistral/mistral-5-flash,gemini/gemini-2.5-flash
```
```

Atlas parle aux modèles par [LiteLLM](https://docs.litellm.ai/docs/providers) : tout fournisseur qu'il prend en charge s'utilise de la même façon. Les essais sur vrai téléphone ont été faits avec Mistral jusqu'ici ; vos retours sur d'autres modèles sont bienvenus. Si votre modèle ne lit pas les images, mettez `ATLAS_VISION=0`.

## L'intégrer à votre outil

```bash
uv add adb-atlas
uv run atlas db upgrade      # une fois, avec ATLAS_DB_URL défini : crée les tables
```

```python
from adb_atlas import Atlas
from adb_atlas.drivers.adb import AdbDriver

atlas = Atlas.from_env()
phone = AdbDriver("SERIAL")            # ou votre code : observe() et execute()

run = atlas.start_run(
    device_id="SERIAL",
    goal="Envoyer {message} à {contact}",   # gardez ce texte identique d'une fois à l'autre
    variables={"message": "On se voit à 20 h", "contact": "Paul"},
)

while True:
    action = run.next_step(phone.observe())
    if action.type in ("done", "failed"):
        break
    if action.type == "need_variable":      # il manque une info, par exemple un code
        run.provide({action.missing.name: input(action.missing.description)})
        continue
    run.report(phone.execute(action))
```

C'est Atlas qui décide quand le but est atteint. Votre outil boucle seulement jusqu'à `done` ou `failed`.

## Voir ce qu'il a appris

La page en direct montre la carte de chaque app, toutes les exécutions et chaque question posée à l'IA. Ci-dessous, le second téléphone réutilise ce que le premier a appris : **0 appel à l'IA**.

<p align="center"><img src="docs/assets/web-runs.png" alt="Liste des exécutions : trois buts appris sur phone-1 avec 4 à 5 appels IA chacun, puis le premier rejoué sur phone-2 avec 0 appel IA" width="90%"></p>
<p align="center"><img src="docs/assets/web-atlas.png" alt="Arbre des écrans de l'app de démonstration, de l'accueil à l'écran final de chaque but" width="60%"></p>

<sub>Les écrans de cette page viennent d'une app fictive et d'une IA simulée.</sub>

## Ce qu'il sait aussi gérer

| | |
|---|---|
| **Popups** | Les reconnaît comme des obstacles, les ferme et continue. |
| **Infos manquantes** | Demande à votre outil un code reçu par e-mail, un mot de passe ou un choix, puis reprend. |
| **Valeurs créées** | Peut inventer un pseudo, un mot de passe ou un code pour une inscription. |
| **Fichiers** | Fait envoyer une photo ou un fichier au téléphone par votre outil, puis le sélectionne. |
| **Navigation** | Rejoint n'importe quel écran connu par la carte, sans IA. |
| **Plusieurs téléphones** | Un atlas partagé : ce qu'un téléphone apprend, tous le savent. |
| **Roues de date** | Les règle en mesurant, pas en devinant. |

<p align="center"><img src="docs/assets/wheel-fr.svg" alt="Réglage d'une roue d'années : essayer un swipe, calculer combien il en reste, puis relire toutes les roues" width="100%"></p>

## Est-ce pour vous ?

- **Vous automatisez ou testez des apps Android**, et vos scripts cassent dès qu'un bouton bouge.
- **Vous pilotez déjà un téléphone avec une IA**, et vous payez les mêmes décisions à chaque fois. Atlas demande une fois, puis rejoue.
- **Vous avez plusieurs téléphones**, et ce que l'un apprend doit servir aux autres.

Ce n'est ni une ferme de téléphones ni un framework de test : il décide, votre outil agit. Il marche sur téléphone et sur émulateur, sans root et sans rien ajouter à l'app.

## Avant de l'utiliser

- **Atlas ne juge pas si une action est risquée.** Si votre outil ne doit pas envoyer, payer ou supprimer sans accord, bloquez l'action de votre côté et appelez `run.finish("aborted")`.
- **Les captures ne sont pas caviardées.** Ce qui est visible sur le téléphone part chez votre fournisseur d'IA et reste dans votre base. `ATLAS_VISION=0` évite d'envoyer les images à l'IA ; le texte de l'écran est toujours envoyé.
- **Les valeurs passées en `Secret`** ne sont jamais envoyées à l'IA comme variables et sont masquées dans la base et les journaux. Elles peuvent quand même apparaître sur un écran qui les affiche.
- **La page web n'a pas de mot de passe.** Elle écoute sur `127.0.0.1` ; laissez-la ainsi.
- N'automatisez que des apps et des comptes pour lesquels vous en avez le droit, dans le respect de leurs conditions d'utilisation.

## Documentation

- [Référence complète](docs/reference.fr.md) : toutes les actions, les options et les limites
- [Notes de conception](docs/superpowers/specs/2026-12-21-adb-atlas-design.md)
- [Liste de contrôle pour tester sur votre téléphone](docs/e2e-checklist.fr.md)

## Développement

```bash
uv sync
uv run pytest
uv run ruff check .
```

Les tests ne demandent ni téléphone ni clé d'IA. Ceux de PostgreSQL sont sautés sans `ATLAS_TEST_PG_URL`.

[`lab/`](lab/README.md) contient une petite app Android avec les situations des vraies apps (popups, listes, interrupteurs, formulaires, menus, choix de photo). Elle vérifie sur un émulateur ce qu'Atlas touche vraiment.

## Licence

[MIT](LICENSE)

Les noms et logos de produits appartiennent à leurs propriétaires et indiquent seulement une compatibilité. Logos issus de [lobe-icons](https://github.com/lobehub/lobe-icons) (MIT).
