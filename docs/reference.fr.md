# ADB Atlas : référence

[English](reference.md) · **Français**

Tout le contrat, en détail. Pour découvrir le projet : [README en français](../README.fr.md), [README in English](../README.md).

Cerveau de navigation pour outils qui pilotent des téléphones Android par ADB.

L'outil appelant donne un **but** (« Envoyer {message} à {contact} », « Poster {photo} avec la description {description} »), des **variables**, et ce qu'il voit à l'écran (dump UI Automator + capture). Atlas répond par **la prochaine action** à exécuter. Il :

- reconnaît les écrans (indépendamment de la langue : le texte affiché n'entre pas dans l'empreinte) ;
- apprend les chemins qui marchent et les rejoue ensuite **sans IA** ;
- consulte une IA (n'importe quel fournisseur via LiteLLM) uniquement sur les écrans inconnus ;
- sait aussi rejoindre un écran déjà connu **par le graphe**, sans aucun appel IA ;
- garde une **fiche par téléphone** (modèle, Android, apps installées) pour que l'IA ouvre une app avec `launch_app` au lieu de la chercher à l'écran.

Conception complète : [docs/superpowers/specs/2026-12-21-adb-atlas-design.md](superpowers/specs/2026-12-21-adb-atlas-design.md).
Validation sur téléphone : [docs/e2e-checklist.fr.md](e2e-checklist.fr.md).

## Installation

Dans un autre projet :

```bash
uv add adb-atlas
```

Pour développer Atlas lui-même :

```bash
uv sync
uv run pytest && uv run ruff check .
```

## Base de données

Atlas stocke écrans, recettes et exécutions dans PostgreSQL. En local :

```bash
docker compose up -d db          # Postgres 16 sur localhost:54329 (user/mdp/base : atlas)
cp .env.example .env             # puis exporter les variables (voir ci-dessous)
uv run atlas db upgrade          # applique les migrations
```

Les tests qui ont besoin de Postgres **créent leur propre base temporaire** (`atlas_test_<id>`) et la suppriment ensuite : ils ne touchent jamais la base `atlas`. Il suffit de donner l'URL du **serveur** (base `/postgres`) :

```bash
export ATLAS_TEST_PG_URL=postgresql+psycopg://atlas:atlas@localhost:54329/postgres
```

## Configuration

| Variable | Rôle |
|---|---|
| `ATLAS_DB_URL` | URL SQLAlchemy de la base (obligatoire), ex. `postgresql+psycopg://atlas:atlas@localhost:54329/atlas` |
| `ATLAS_MODEL` | modèle IA au format LiteLLM `fournisseur/modèle`, ou une chaîne de repli séparée par des virgules (`mistral/mistral-5-flash,gemini/gemini-2.5-flash`) : le premier fournisseur qui répond est conservé. Inutile pour la navigation par le graphe |
| `ATLAS_VISION` | `1` (défaut) envoie aussi la capture à l'IA ; `0` pour un modèle sans images |

Les clés des fournisseurs se mettent dans **la variable standard de chaque fournisseur** (Atlas ne les lit pas lui-même).

### Changer de fournisseur IA

Atlas est indépendant du LLM. Il suffit de changer `ATLAS_MODEL` et la clé correspondante ; rien d'autre. Les recettes déjà apprises ne dépendent pas du modèle.

```bash
# Mistral
export ATLAS_MODEL=mistral/mistral-large-latest      MISTRAL_API_KEY=...
# Gemini
export ATLAS_MODEL=gemini/gemini-2.5-flash           GEMINI_API_KEY=...
# OpenAI
export ATLAS_MODEL=openai/gpt-4o                     OPENAI_API_KEY=...
# Anthropic
export ATLAS_MODEL=anthropic/claude-sonnet-5-6       ANTHROPIC_API_KEY=...
# Ollama (local ; choisir un modèle à vision, sinon ATLAS_VISION=0)
export ATLAS_MODEL=ollama/llama3.2-vision            OLLAMA_API_BASE=http://localhost:11434
```

Les noms de modèles évoluent : voir la liste LiteLLM de chaque fournisseur. Tout autre fournisseur pris en charge par LiteLLM (DeepSeek, Qwen, Grok, Groq, OpenRouter…) se configure de la même façon.

## Intégration dans votre outil

```python
from adb_atlas import Atlas, AtlasConfig, File, Observation, Outcome, Secret

atlas = Atlas.from_env()
# ou : Atlas(AtlasConfig(db_url="postgresql+psycopg://…", model="mistral/mistral-large-latest"))

run = atlas.start_run(
    device_id="emulator-5554",                    # identifiant libre fourni par l'appelant
    goal="Envoyer {message} à {contact}",         # modèle de but : chaîne STABLE entre exécutions
    variables={"contact": "Paul", "message": "Salut"},
    entity_vars=["contact"],                      # optionnel : variables qui désignent une entité
    # autre exemple :
    # goal="Poster {photo} avec la description {description}",
    # variables={"photo": File(path="/chemin/local/plage.jpg"), "description": "Vacances"},
)

while True:
    obs = Observation(
        ui_dump=xml_str,              # sortie de `uiautomator dump`
        screenshot=png_bytes,         # optionnel mais recommandé
        package="com.google.android.apps.messaging",
        activity=".ui.ConversationListActivity",   # optionnel (dumpsys)
        screen_size=(1080, 2400),
        locale="fr-FR",               # optionnel
        # device_info=DeviceInfo(…),  # optionnel, à la 1re observation : voir « Fiche appareil »
    )
    action = run.next_step(obs)
    if action.type in ("done", "failed"):
        break
    if action.type == "need_variable":
        # votre outil obtient la valeur, puis Atlas redemande sur le même écran
        run.provide({action.missing.name: demander(action.missing.description)})
        continue
    outcome = mon_outil.execute(action)           # l'appelant exécute l'action (query comprise)
    run.report(outcome)                           # Outcome(ok=True) ou Outcome(ok=False, error="…")

# Ici Atlas a renvoyé `done` ou `failed` : l'exécution est DÉJÀ close, rien d'autre à appeler.
```

Garde-fou de l'appelant : votre outil refuse une action et s'arrête de lui-même avec `finish("aborted")` (le seul autre appel à `finish` est le forçage facultatif `finish("done")`, voir le contrat) :

```python
while True:
    action = run.next_step(observation())
    if action.type in ("done", "failed"):
        break
    if mon_garde_fou_refuse(action):   # ex. envoi final bloqué
        run.finish("aborted")          # valide les étapes déjà exécutées
        break
    run.report(mon_outil.execute(action))
```

Contrat :

- **C'est Atlas qui décide quand le but est atteint.** Il reconnaît l'écran final qu'il a appris (ex. le message apparaît dans la conversation) et renvoie `done`. L'outil appelant n'a pas besoin d'être intelligent : il boucle jusqu'à `done` ou `failed`. Un `done` de l'IA sur un écran inconnu devient l'écran terminal appris pour ce but, à condition qu'au moins une étape du but ait été exécutée plus tôt dans l'exécution.
- `run.finish("aborted")` sert à **votre propre garde-fou** : votre outil s'arrête de lui-même (envoi final bloqué). Les étapes déjà exécutées sont quand même validées comme apprises ; la dernière action proposée mais non exécutée ne l'est pas.
- `run.finish("aborted", learn=False)` sert à une **annulation par une personne** (elle a peut-être arrêté parce que le chemin était mauvais) : aucune étape n'est validée. C'est ce que font Ctrl-C en CLI et **Arrêter** dans la console.
- Quand Atlas renvoie `done` ou `failed`, **l'exécution est déjà close** : n'appelez pas `finish`. Appeler `finish` avec un *autre* statut après `done`/`failed` lève `RunFinishedError` ; répéter le *même* statut est sans effet.
- `run.finish("done")` est un forçage facultatif : vous déclarez vous-même le but atteint.
- Une exécution jamais terminée (crash) expire après `run_timeout` (30 min par défaut, ou le `timeout` donné à `start_run`) et n'est pas validée. L'expiration se fait **par `run_timeout`** sur la ligne en base (au prochain `start_run`/`navigate` d'un processus quelconque) : un objet `Run` encore vivant dont la ligne a été passée en `expired` par un autre processus (inactif plus de `run_timeout` entre deux appels) **continue d'écrire** ses étapes, puis son statut final et ses validations. Réglez `run_timeout` au-dessus de la plus longue pause possible entre deux `next_step` ; pour une attente longue ponctuelle (code reçu par e-mail…), préférez le `timeout` de `start_run` (7 jours au plus), propre à cette exécution.
- Après `done`/`failed`, `next_step`/`report` lèvent `RunFinishedError`. Répéter `finish` avec le même statut est sans effet.
- `max_steps` (30 par défaut, `AtlasConfig.max_steps`) borne la longueur d'une exécution : au-delà, `failed`.
- Un écran qui semble charger a droit à 4 `wait` de suite, puis il est traité comme les autres (une barre de progression peut faire partie de la page). Un dump sans aucun élément d'app (téléphone verrouillé, interface système) a droit à 8 `wait`, puis `failed` avec ce motif.

### Garde-fous : c'est à l'appelant

Atlas trouve et apprend le chemin ; **il ne juge pas si une action est risquée**. Si votre outil ne doit pas envoyer, payer ou supprimer sans validation, c'est à lui de bloquer l'exécution de l'action concernée, puis d'appeler `run.finish("aborted")`.

### Types de variables

| Type | Usage |
|---|---|
| `str` | texte tel quel ; peut figurer dans l'objectif (`{contact}`) et dans les sélecteurs appris |
| `Secret("…")` | mot de passe, code… **Jamais envoyé à l'IA, jamais stocké** (la base et la page web montrent `***`). Ne s'affiche pas dans `repr`/`str` |
| `File(path="/chemin/local", mime=None)` | fichier à envoyer au téléphone, via l'action `push_file` |

### Actions et ce que l'appelant doit faire

`action.source` vaut `"atlas"` (rejouée depuis une recette apprise) ou `"ai"` (décidée par l'IA). `action.reason` donne une explication courte pour vos logs. Les coordonnées éventuelles sont dans `action.target` (`selector`, `bounds` résolus sur l'écran courant, `rel_point` de secours).

| `type` | Ce que l'appelant fait |
|---|---|
| `tap` | taper sur `target` (centre de `bounds`) |
| `long_press` | appui long sur `target` |
| `type_text` | taper `action.text` (variables déjà résolues) dans le champ ciblé. `action.secret_in_plain_field` est vrai quand le texte contient un `Secret` et que le champ n'est pas un champ mot de passe : normal pour un code ou un mot de passe affiché en clair, suspect dans une conversation ; c'est à votre outil de refuser |
| `swipe` | glisser dans `action.direction` = **la direction que prend le DOIGT** (`"up"` fait défiler vers les éléments plus bas). Atlas redemande un swipe tant que la cible n'est pas visible (jusqu'à `max_scrolls`) |
| `back` | touche Retour |
| `home` | touche Accueil |
| `launch_app` | lancer `action.package`. Si `action.cold` est vrai : **forcer l'arrêt de l'app puis la lancer** (uiautomator2 `app_start(pkg, stop=True)`, ou `am force-stop <pkg>` puis lancement), pour qu'elle s'ouvre sur son écran principal et non sur le dernier écran qu'elle reprendrait |
| `wait` | dormir environ 1 s puis ré-observer (chargement, écran invalide) ; ne pas considérer comme une erreur |
| `push_file` | copier `action.file_path` sur le téléphone (ex. `/sdcard/Pictures/…`) **et déclencher l'indexation média**, pour que la photo apparaisse **en premier** dans le sélecteur. La recette apprise dit alors « premier élément », valable quel que soit le fichier |
| `query` | une **question au téléphone**, en liste fermée (`action.query`) : exécuter puis répondre avec `run.report(Outcome(ok=True, data=…))`, voir « Fiche appareil » ; ne change pas l'écran |
| `need_variable` | une info manque (`action.missing` : `name`, `description`, `kind`, `secret`, `options`) : obtenir la valeur, appeler `run.provide({nom: valeur})` puis `next_step` à nouveau, ou abandonner avec `finish("aborted")`. Voir « Entrées fournies par l'appelant » |
| `done` | but atteint : arrêter la boucle |
| `failed` | impossible (raison dans `action.reason`) ou `max_steps` dépassé : arrêter la boucle |

Après chaque action exécutée, appelez `run.report(Outcome(ok=...))`. Un échec d'exécution (élément introuvable, exception ADB) doit être signalé avec `ok=False` : Atlas change alors de stratégie.

### Entrées fournies par l'appelant (code reçu par e-mail ou SMS, mot de passe, choix)

Certaines infos, Atlas ne peut pas les connaître : le code de vérification envoyé par e-mail, un mot de passe, le choix d'un compte. Déclarez celles que votre outil sait obtenir avec `resolvables` ; l'IA **reprend ces noms** dans `need_variable`, ce qui permet à votre outil de brancher chaque nom sur son propre « résolveur ». Pour une info non déclarée, l'IA invente un nom court en snake_case.

`action.missing.kind` vaut `text`, `otp_email`, `otp_sms`, `password`, `choice` (`options` = les choix visibles, 20 au plus) ou `file`. `secret` est toujours vrai pour `otp_*` et `password` : `provide()` enveloppe alors une simple `str` dans un `Secret` (jamais envoyée à l'IA, jamais stockée).

Scénario « code par e-mail », de bout en bout :

1. 1re exécution : sur l'écran du code, l'IA répond `need_variable` `otp_email` (`kind="otp_email"`). L'exécution reste `running` pendant que votre outil attend le mail.
2. Votre outil appelle `run.provide({"otp_email": code})` ; l'IA est redemandée et apprend « taper `{otp_email}` + Valider ». L'étape apprise garde ce qui a été demandé (nom, type, secret, description).
3. Exécutions suivantes : arrivé sur cet écran sans `otp_email`, Atlas renvoie **lui-même** le même `need_variable`, **sans appeler l'IA** ; après `provide()`, la recette reprend à cette étape, toujours sans IA. Les noms restent donc stables d'une exécution à l'autre.

```python
from datetime import timedelta
from adb_atlas import ResolvableSpec

run = atlas.start_run(
    "emulator-5554", "Se connecter à {compte}", {"compte": "moi@exemple.fr"},
    resolvables=[ResolvableSpec(name="otp_email", kind="otp_email",
                                description="code reçu par e-mail")],
    timeout=timedelta(hours=1),        # attente longue : l'exécution n'expire pas
)
while True:
    action = run.next_step(observation())
    if action.type in ("done", "failed"):
        break
    if action.type == "need_variable":
        if action.missing.name == "otp_email":
            code = fetch_code_from_mailbox()       # votre fonction, peut attendre
            run.provide({"otp_email": code})       # str enveloppée en Secret
            continue
        run.finish("aborted")                      # info que l'outil ne sait pas fournir
        break
    run.report(mon_outil.execute(action))
```

`timeout` remplace `run_timeout` pour cette exécution seulement (colonne `runs.timeout_s`, 7 jours au plus, sinon `ValueError`) : l'expiration de chaque exécution suit le sien. Le secret déclaré par l'appelant l'emporte : si `pwd` est déclaré `password` et que l'IA demande `pwd` en `text`, la demande devient `password`, secrète (et l'étape apprise le garde). Descriptions et choix écrits par l'IA sont débarrassés des caractères de contrôle (200 caractères au plus pour la description). Un obstacle global (popup) n'émet jamais `need_variable` : s'il lui manque une variable, l'IA est consultée.

### Variables créées par Atlas (pseudo, mot de passe, code)

Pour une inscription, vous pouvez laisser Atlas **créer** certaines variables au lieu de les fournir : `start_run(..., generate=[...])`. Une simple `str` vaut `GenerateSpec(name=..., kind="text")`.

- `text` (pseudo, nom affiché…) : c'est l'IA qui écrit la valeur, en respectant les contraintes visibles à l'écran et l'indice `hint` ; elle la renvoie dans le champ `generated` de sa réponse (100 caractères imprimables au plus, sinon réponse invalide, redemandée) et la recette, elle, tape toujours `{pseudo}`, jamais la valeur. Si une recette a besoin de la valeur et que l'IA ne l'a pas donnée, Atlas fait **un** appel de plus avec l'indice `generate pseudo` ; toujours rien : `need_variable` habituel. Une fois créée, c'est une variable texte normale (stockée en clair, montrée à l'IA comme les autres). Une date créée peut servir de cible à un `adjust` (voir plus bas). Une valeur que l'IA donne dans `generated` pour un nom absent de `generate` est ignorée : si la recette utilise ce nom, Atlas le demande à votre outil par `need_variable` (`file` pour un envoi de fichier, `password` et secret pour un champ mot de passe ; un nom égal à un type secret, `password`, `otp_sms` ou `otp_email`, est demandé avec ce type, et un mot de passe ou un code créé par Atlas reste secret dans la recette).
- `password` : tiré **localement** (`secrets`), 16 caractères par défaut (`GenerateSpec.length`, ou un nombre / une plage de l'indice : `12`, `8-12` → 12 ; borné à 6–64 ; en CLI et console `mdp:password:12`) avec au moins une majuscule, une minuscule, un chiffre et un symbole parmi `!@#%*-_` ; `code` : 6 chiffres par défaut (même règle, borné à 4–12). Ce sont des `Secret` : jamais envoyés à l'IA, masqués dans la base, le journal et les sorties.
- Le nom ne doit être ni une variable fournie ni une entrée `resolvables` (`ValueError`).
- **Regénération** : si l'IA refuse la valeur (`need_variable` sur ce nom, par exemple « pseudo déjà pris », éventuellement avec une nouvelle valeur dans `generated`), elle est remplacée (texte : par l'IA ; mot de passe/code : nouveau tirage), 5 fois au plus par nom et par exécution ; ensuite, c'est le `need_variable` habituel (votre outil fournit la valeur, ou l'exécution s'arrête) et la valeur en usage est conservée. Une nouvelle valeur texte non sollicitée est ignorée. Un mot de passe ou un code n'est regénéré que sur l'écran où il a été tapé la première fois : ailleurs (par exemple l'écran de connexion), la demande va à votre outil, pour ne jamais remplacer en silence le vrai mot de passe. Une valeur fournie par `provide()` n'est jamais remplacée. Les anciennes valeurs secrètes (regénérées ou remplacées par `provide()`) restent masquées partout : l'écran peut encore les montrer.
- **Rejeu** : une étape apprise « taper `{pseudo}` » sans `pseudo` mais générable crée la valeur (texte : un appel IA sur cet écran avec l'indice `generate pseudo`, la recette continue ensuite sans IA ; mot de passe/code : tirage local, sans IA) au lieu de `need_variable`.
- `run.generated` renvoie une copie `{nom: valeur}` des variables créées (`Secret` pour mot de passe et code) : à conserver par votre outil (le mot de passe du compte créé !). `run.generated_history` donne toutes les valeurs créées par nom, la plus ancienne d'abord (une ancienne a pu être utilisée).

```python
from adb_atlas import GenerateSpec, Secret

run = atlas.start_run(
    "emulator-5554", "Créer un compte", {"email": "moi@exemple.fr"},
    generate=["pseudo", GenerateSpec(name="mdp", kind="password"),
              GenerateSpec(name="nom", hint="prénom et nom crédibles")],
)
# ... boucle habituelle ...
for nom, valeur in run.generated.items():
    garder(nom, valeur.reveal() if isinstance(valeur, Secret) else valeur)
```

**Roues et carrousels.** Une recette de l'IA est coupée juste après **3 swipes consécutifs** (le reste est abandonné, avant d'être servi comme avant d'être stocké ; une recette déjà stockée avec plus de swipes n'est rejouée que jusqu'au 3e, puis l'IA est consultée et la recette est réenregistrée coupée) : un swipe peut faire défiler plusieurs éléments (une roue d'années), une longue suite à l'aveugle dépasserait la cible. L'IA revoit l'écran après ces 3 swipes et continue. `start_run(..., max_steps=N)` change la limite d'étapes pour une exécution.

### Roues, sélecteurs et boutons +/− : l'étape `adjust`

Pour régler une **roue** (année, mois, jour, heure), un sélecteur ou un compteur à boutons **+/−** sur la valeur d'une variable, l'IA ne planifie plus de swipes à l'aveugle : elle **décrit le contrôle une seule fois** dans une action `adjust` (l'élément qui affiche la valeur, la roue à glisser avec son orientation ou les boutons + et −, la variable cible comme `{naissance}` et la partie voulue : `year`, `month`, `day`, `hour`, `minute` ou `whole`). Atlas règle ensuite le contrôle **lui-même, sans IA**, quelle que soit l'app :

- il lit la valeur affichée : l'élément sélectionné d'une roue défilante (sinon celui le plus proche du centre), ou un élément séparé, même un champ de saisie : il est seulement **lu**, jamais rempli, et un champ mot de passe est refusé ;
- dans un texte qui contient plusieurs nombres, seule une lecture **sans ambiguïté** est acceptée (`December 22, 2016` → jour 22, année 2016 ; le jour de `03/04/2008` n'est pas lisible), jamais « le premier nombre » ;
- si aucune valeur n'est encore lisible (texte indicatif du champ), un seul mouvement d'essai la fait apparaître, sinon échec ;
- un premier swipe (ou un tap sur + / −) **calibre** : « un swipe change la valeur de combien ? » (signe compris ; rien ne change : essai dans l'autre sens, puis échec) ;
- il calcule le nombre de swipes restants, les sert sans jamais dépasser la cible, puis **affine** avec des swipes courts sur une portion centrée de la roue (son élément central s'il est connu, sinon la moitié ; plus long si rien ne bouge, plus court si plusieurs éléments passent, 4 longueurs au plus) ou ±1 ; un passage de 59 à 0 (roue cyclique) n'est pas pris pour une mesure ;
- **avant de continuer**, si des réglages consécutifs ont servi au moins une action, il sert **un `wait`**, puis relit **toutes** leurs valeurs et reprend celles qui ont changé (roue encore en mouvement, jour ramené à la longueur du mois), 3 relectures au plus. Un réglage impossible pour l'instant (jour 31 en février) est repoussé une fois après les suivants. Si l'un d'eux échoue, ou si l'envoi reste sans effet, et que l'IA donne une nouvelle recette pour le même écran, les réglages déjà faits ou repoussés sont remis en tête (relus, et appris avec elle), sauf ceux qu'elle répète ou dont elle règle le contrôle autrement ; ils sont oubliés une fois l'écran quitté par une étape du but. Si l'un de ces contrôles n'est plus visible, la nouvelle recette est servie mais pas apprise. De même quand un contrôle sert à **deux valeurs** (onglets début / fin sur les mêmes roues, boutons + / − du champ sélectionné) : un réglage fait avant une autre étape qui a changé l'écran (changement d'onglet) n'est pas remis en tête, et une recette qui ne le reprend pas est servie sans être apprise. Une recette qui laisse de côté un réglage **échoué**, ou à qui il manque l'étape faite avant un réglage remis en tête (l'onglet à choisir), est elle aussi servie sans être apprise ;
- la cible est toujours une variable, fournie ou créée par Atlas ; si elle n'est ni l'une ni l'autre, votre outil reçoit un `need_variable` (sa description indique le format attendu) au lieu d'un échec. Un secret est refusé ;
- la date cible se lit dans les formats `jj/mm/aaaa`, `j/m/aaaa`, `aaaa-mm-jj`, `jj-mm-aaaa`, `jj.mm.aaaa` (avec `hh:mm` éventuel) et `hh:mm` ; une date `a/b/aaaa` ambiguë se lit jour d'abord, sauf si `b` ne peut pas être un mois (> 12). Le mois peut aussi être écrit en toutes lettres, avec le jour et l'année sur 4 chiffres (`Dec 22 2001`, `22 décembre 2001`) : jour et année sont lus par Atlas, et l'IA dit comment ce mois s'écrit sur la roue.

**Votre outil ne reçoit jamais d'action `adjust`** : seulement des `swipe` (direction + `bounds` de la roue, ou d'une portion centrée pour affiner), des `tap` et un `wait` avant la relecture, à exécuter et signaler comme d'habitude ; Atlas relit la valeur à chaque observation. Chaque swipe, tap ou `wait` compte dans `max_steps` (augmentez-le au besoin : `start_run(..., max_steps=N)`, option `--max-steps` de la CLI, champ de la console, qui vaut 100 s'il est vide). Le journal web montre le déroulé, par exemple `adjust year 2008→1997: swipe 3/5` (`1/?` pendant le calibrage).

Valeurs **texte** (noms de mois…) : l'IA donne en plus `display`, la cible telle qu'elle est écrite dans l'élément lu **pour cette exécution** (par exemple `Oct` ; elle est reconnue comme mot entier dans un texte plus long : `December` dans `December 22, 2016`, mais pas `Dec`). Cette valeur dépend de la variable : elle n'est **jamais stockée dans la recette**. Elle apparaît en revanche dans le journal de l'exécution (raison des étapes, `run_steps`) et dans celui des appels IA (`ai_calls`). Au rejeu, Atlas la redemande **une fois par exécution et par étape** (indice `adjust display for {naissance} part month: …`, qui donne la valeur visée, par exemple `month 11`, et le texte affiché ; appel journalisé comme les autres), puis avance d'un élément à la fois jusqu'à afficher `display` (casse et accents ignorés), 24 actions au plus. Un `display` qui correspond déjà au texte affiché avant tout mouvement est **vérifié par un second appel IA** (« est-ce bien le mois 11 ? ») : l'IA a pu recopier la valeur affichée au lieu de la cible. Un `display` donné alors que le champ n'affichait encore aucune valeur (texte indicatif) est une supposition (`Dec` lu sur la roue, alors que le champ écrit `December`) : il est redemandé une fois, avant le premier mouvement, dès que le champ affiche une valeur. Si une roue cyclique revient à son point de départ sans l'avoir montré, Atlas le redemande aussitôt, une fois par réglage, au lieu de refaire un tour ; un seul swipe plus court vérifie ensuite qu'aucune valeur n'a été sautée, sinon échec (sans repousser ce réglage après les suivants). Un `display` donné avant que la variable n'ait une valeur est toujours redemandé. `provide()` qui change la variable efface ce `display`.

Garde-fous : 3 changements de sens au plus (sinon la valeur « oscille » autour de la cible), 60 actions par réglage (24 en texte), une valeur qui ne bouge dans aucun sens, qui change de façon incohérente, qui ne tient pas une fois réglée, une cible absente de la roue (19 h sur une roue de 1 à 12), une valeur illisible : dans tous ces cas l'IA est consultée avec un indice `adjust failed: …` et la recette compte un échec comme pour toute étape. Une cible qui référence un `Secret` est refusée (réponse invalide : la comparer l'exposerait). L'étape `adjust` est apprise et rejouée comme les autres (sélecteurs sans texte, contrôles d'instance, « déjà exécutée ») : la 2e exécution, avec une autre date, règle la roue **sans aucun appel IA**. Les réponses de l'IA qui contiennent encore une suite de swipes restent coupées à 3.

### Apprentissage et rejeu

- Les recettes sont rangées **par écran** et **par modèle de but** : clé = (modèle de but, écran). D'où l'importance d'un `goal` stable (« Envoyer {message} à {contact} », pas « Envoyer Salut à Paul »).
- Plusieurs actions sur un même écran (taper le message, puis Envoyer) sont apprises ensemble ; l'état de l'écran (champ vide ou rempli, bouton actif ou non) est pris en compte pour ne pas rejouer la même action en boucle.
- Les popups sont apprises comme **obstacles globaux** : franchies quel que soit le but. Une recette d'obstacle ne fait que **fermer** : 1 ou 2 étapes parmi tap, appui long, retour, attendre. Une réponse de l'IA « obstacle » qui fait autre chose (saisir, lancer une app, défiler, plus de 2 étapes) est apprise comme recette du but, pas comme obstacle (le journal des appels IA le note). Si l'IA, consultée sur un écran d'obstacle (par exemple la popup vient de disparaître mais l'écran est encore reconnu comme elle), répond une action du but, cette réponse est servie une fois et n'est jamais ajoutée à la recette de l'obstacle.
- La reconnaissance ignore les textes affichés (donc la langue) : changer la langue du téléphone ne duplique pas les écrans.
- **Popups et boîtes de dialogue** : beaucoup ont la même structure (« OK » ici, « SUPPRIMER » là). Dans un obstacle, dans une fenêtre plus petite que l'écran ou sur un bouton standard de boîte de dialogue (`android:id/button…`), le libellé appris doit être celui affiché, quelle que soit la langue ; sinon l'IA est redemandée (une fois par langue).
- **Un élément nouveau posé sur un écran connu** (un volet, une publicité) en fait un autre écran : sa recette est apprise à part et celle de l'écran du dessous reste intacte. Une réponse « obstacle » ne remplace jamais une recette qui a déjà fonctionné.
- **Un appui qui ne change que son propre libellé** (Suivre → Suivi) compte comme réussi (pas si seuls des chiffres ont changé, ni si la liste a bougé). Il n'est ensuite rejoué que sous le libellé qu'il avait : si c'est déjà fait, l'IA est consultée au lieu de le défaire.
- **Réponses aux popups** : elles sont liées à leur question. Un « OK » appris sur un message n'est pas touché sur un autre : l'IA est consultée une fois par message, puis chaque réponse est rejouée sur le sien. Seule une empreinte du message est stockée ; les chiffres et les valeurs des variables n'en font pas partie, donc « Payer 5 € » et « Payer 500 € » comptent comme la même question. Une icône ou une croix ferme n'importe quel message. Cela vaut pour les écrans que l'IA a dits obstacles, les fenêtres plus petites que l'écran, et les cadres ou boutons dont l'identifiant indique une boîte de dialogue.
- **Interrupteurs et cases** : touchés de nouveau seulement dans l'état où ils ont été appris. Déjà activé : l'IA est consultée, rien n'est désactivé.
- **Boutons identiques** (un « Ajouter » par ligne) : retrouvés par le texte de leur ligne, pas par leur rang.
- **Le clavier** ne fait pas partie de la page : l'ouvrir ne change pas l'écran reconnu. Ses lettres ne sont pas envoyées à l'IA, ses autres touches (« Rechercher », « Suivant ») le sont. Les écrans appris clavier ouvert avant cette règle sont redemandés une fois à l'IA.
- **« La première photo du sélecteur »** veut dire la première par sa place. Certains sélecteurs trient par date, d'autres par nom.
- **Un appui a marché** si la structure, un état, son propre texte ou un texte hors des listes a changé. Des chiffres seuls (une horloge, un compteur) ne comptent pas.
- Les boutons de popup, interrupteurs et boutons identiques appris avant ces règles sont vérifiés une fois par l'IA. La navigation sans IA ne peut pas demander : elle s'arrête là tant qu'une exécution normale ne les a pas réappris.
- **Lignes de liste** dont le texte est à l'intérieur (Réglages Android, listes de contacts) : elles sont retrouvées par leur premier texte, pas par leur rang, qui dépend de l'endroit où le défilement s'est arrêté. Si la ligne n'est pas à l'écran, Atlas fait défiler ou demande à l'IA, une fois par langue. Les lignes apprises avant cette règle sont vérifiées une fois par l'IA, puis réparées.
- **Éléments visés par leur place** (première photo d'un sélecteur, dont le libellé est la date, onglet avec un compteur) : l'IA les marque ainsi et leur libellé n'est pas gardé. Au plus 3 sélecteurs sont gardés par étape, par emplacement et par langue.
- Au rejeu, si l'élément visé est hors de l'écran, Atlas fait défiler (swipe) jusqu'à ce qu'il apparaisse. Un sélecteur dont le texte a été appris dans la même langue que celle du téléphone vise **exactement** cet élément : si ce texte n'est pas à l'écran, Atlas ne tape jamais une autre ligne de la liste « par défaut » (il fait défiler ou redemande à l'IA).
- **Règle de rejeu** (conception §5.4) : une recette n'est rejouée sans IA que si elle a **plus de succès que d'échecs récents** (échecs consécutifs depuis le dernier succès), ou si elle a été créée ou modifiée pendant l'exécution en cours. Une recette est comptée en succès quand l'exécution qui l'a exécutée se termine en `done` ou en `aborted` ; une exécution `failed` ne valide rien. Conséquence : ce qu'une exécution `failed` a appris n'est **pas** rejoué la fois suivante, l'IA est reconsultée ; ce qu'une exécution `done` ou `aborted` a confirmé est rejoué. Même règle pour les obstacles globaux, y compris pendant la navigation par le graphe.
- **« Déjà exécutée dans cette exécution »** : dès qu'**une étape** de la recette d'un écran a été servie, cette recette n'est **plus jamais rejouée à l'aveugle dans la même exécution** (ni reprise à l'étape 1). Si l'app revient sur cet écran (par exemple la liste après un envoi), Atlas demande à l'IA quoi faire, en lui signalant que la recette de cet écran a déjà été exécutée et combien de ses étapes l'ont été (par exemple « 1 of 2 steps executed » ; l'historique le montre). Cela évite de renvoyer le même message en boucle. La réponse de l'IA à ce second passage est **servie seulement** : elle ne remplace jamais la recette apprise au premier passage (sinon un simple « retour » écraserait « taper + Envoyer »), même si elle doit ensuite être réparée ou prolongée par l'IA. Les obstacles globaux (fermer une popup) restent rejouables, sauf s'ils demandent une variable absente de l'exécution : l'IA est alors consultée, sans `need_variable`.
- **Obstacle au milieu d'une recette** : si une popup (obstacle global) interrompt une recette, par exemple juste après Envoyer, la recette est mise de côté. Quand son écran revient après le ou les obstacles, elle **reprend à l'étape où elle s'était arrêtée** (jamais depuis le début, donc jamais de second envoi). Si une autre recette de but démarre entre-temps sur un autre écran, la recette interrompue est abandonnée (et l'écran compte comme déjà exécuté).
- La 2e exécution d'un même but (après un `done` ou un `aborted`) doit donc être entièrement `[atlas]`, sans appel IA.

### Écrans génériques et écrans propres à une instance

Certains écrans ont la même structure quel que soit le contact, le profil ou l'objet affiché : une conversation avec Paul et une conversation avec Marie sont **le même écran** pour Atlas (la reconnaissance ignore les textes). Rejouer « taper {message} + Envoyer » sur la conversation qu'une app a rouverte d'elle-même enverrait le message **au mauvais destinataire**.

C'est **l'IA qui décide**, quelle que soit l'app : à chaque réponse, le champ `screen_instance` liste les variables du but auxquelles l'écran est propre, **avec l'élément qui affiche l'instance** : `[{"template": "{contact}", "element_index": 3}]` pour une conversation dont l'en-tête (#3) montre le contact, `{profile}` pour une page de profil (le nom du profil), un fil d'e-mails, une fiche produit… ; ou `[]` pour un écran **générique** (liste, menu, réglages, popup). Une variable inconnue rend la réponse invalide (l'IA est relancée une fois). L'élément désigné doit être **non éditable** : un champ de saisie (ce qu'Atlas a tapé) est ignoré, le modèle est gardé sans élément. S'il est dans une liste défilante (une bulle de l'historique), Atlas prend à sa place l'unique élément hors liste qui affiche la valeur ; s'il n'y en a pas exactement un, l'élément est ignoré (modèle gardé). Un obstacle global n'a jamais de modèle d'instance.

**Nœud d'instance.** La recette mémorise, par modèle, le **nœud d'instance** (`policies.instance_nodes`, visibles sur la page web de l'écran ; `policies.instance_templates` reste la liste des modèles) : un sélecteur (identifiant, chemin dans l'arbre, classe) **sans aucun texte**, donc la valeur (le numéro, le nom) n'est jamais stockée.

**Ne jamais perdre une protection.** À chaque enregistrement (nouvelle recette, extension, réparation, réponse servie seulement), les modèles d'instance sont l'**union** de ceux de la recette existante, de ceux de la réponse et de la détection automatique : une réponse de l'IA qui oublie `screen_instance` ne rend jamais un écran générique. Pour un même modèle, le nœud déjà appris est gardé ; sinon celui de l'IA ; sinon celui de la détection. Exception : si le nœud appris ne désigne plus rien à l'écran (mise à jour de l'app), il est abandonné : l'élément de l'IA le remplace, ou à défaut le modèle reste sans nœud (règle « tout l'écran »).

**Détection automatique (seulement si fiable).** Quand une recette de but est enregistrée, Atlas regarde chaque variable texte du but (et chaque variable d'entité, voir plus bas), hors `Secret` et `File`, dont la valeur a au moins 3 lettres ou 6 chiffres. Si **exactement un** élément non éditable, hors liste défilante, l'affiche (règle de comparaison ci-dessous), l'écran est marqué propre à cette variable, avec cet élément comme nœud d'instance. Zéro ou plusieurs éléments : rien n'est marqué (dans le doute, Atlas ne fait rien). Une variable que la recette **tape** sur cet écran n'est jamais détectée (la valeur tapée se répète dans des résultats de recherche ou une puce de destinataire sans prouver l'écran). Cette détection s'ajoute à l'avis de l'IA, elle ne le remplace pas.

**Variables d'entité (indice de l'appelant).** `start_run(..., entity_vars=["contact"])` (CLI : `--entity contact`, répétable) dit quelles variables désignent une entité (contact, utilisateur, profil…). L'IA reçoit la ligne « Entity variables: contact » et la consigne : les écrans qui montrent une entité précise de ces variables (conversation, profil, fil…) **doivent** être déclarés dans `screen_instance` avec l'élément qui la montre. Ces variables alimentent aussi la détection automatique, même si le modèle de but ne les cite pas. Un nom absent de `variables` lève `ValueError` dans `start_run` (aucune exécution créée). Rien de nouveau n'est stocké : c'est un réglage de l'exécution.

**Protection contre le mauvais destinataire** : avant de rejouer la recette d'un écran propre à une instance, Atlas vérifie que la valeur de chaque variable est **affichée** :

- **par le nœud d'instance** quand il est connu : seul le texte (ou la description) de ce nœud est comparé, et il doit être **exactement** la valeur (mêmes mots ; « Paul, Marie et Jean » ne prouve pas la conversation avec Paul). Le numéro du contact cité dans une bulle de l'historique ou ailleurs à l'écran ne prouve rien. Si le nœud n'est plus à l'écran, l'instance est « non affichée » ;
- sinon, sur **tout l'écran**, mais seulement les éléments non éditables, **hors listes défilantes** (l'historique des messages est exclu) et hors barre d'état.

Règle de comparaison : casse, accents (`Léa` = `Lea`) et ponctuation ignorés, puis comparaison **par mots entiers** ; sans nœud connu, les mots de la valeur doivent apparaître côte à côte et dans l'ordre (`Paul` est trouvé dans « Paul Martin », jamais dans « Paulette » ; `Al` n'est jamais trouvé dans « Salut »). Pour un numéro (valeur faite de chiffres), seuls les chiffres comptent, sur une suite de nombres **complète** (aucun nombre ne la précède ni ne la suit : `123456` n'est pas trouvé dans « 12 34 56 78 » ni dans « Order 123 456 789 », `345678` pas dans « 12 34 56 78 ») : même longueur → égalité stricte (`1123456789` ≠ `2123456789`) ; longueurs différentes (indicatif) → les 9 derniers chiffres, quand les deux en ont au moins 9 (`06 12 34 56 78`, `0612345678` et `+33 6 12 34 56 78` sont équivalents). Une valeur de moins de 3 lettres, ou de moins de 6 chiffres, ne peut pas être vérifiée : instance « non affichée », l'IA décide.

Si l'instance n'est pas affichée :

- rien n'est rejoué : l'IA est consultée avec l'indice « this screen is specific to {contact}: the shown instance does not match » ;
- sa réponse est **servie pour ce passage seulement**, sans remplacer la recette apprise (règle : une réponse n'est enregistrée que si toute l'instance, union ci-dessus, est affichée) ;
- si cette réponse servie va jusqu'au bout et fait plus que naviguer (autre chose que retour, accueil, lancer une app, attendre, défiler), la recette apprise de l'écran compte comme **déjà exécutée** dans cette exécution : jamais de second envoi si l'app revient sur la bonne conversation. Un simple « retour » depuis la mauvaise conversation ne compte pas : la recette sera rejouée sur la bonne ;
- avant **chaque étape suivante** de toute recette de but propre à une instance (apprise par l'IA ou rejouée), et à la reprise après un obstacle, Atlas revérifie l'instance : si elle était vérifiée au départ, elle doit toujours être affichée ; si elle ne pouvait pas l'être (en-tête qui montre un nom, variable qui est un numéro), les mêmes textes doivent toujours la montrer (le nœud d'instance, ou à défaut tous les textes non éditables de l'écran, listes comprises) ; un nœud d'instance introuvable ne prouve jamais rien. Sinon (autre conversation après la saisie ou après une popup), la recette s'arrête et l'IA est consultée : jamais d'envoi dans une autre conversation.

**Écran terminal.** Une recette rejouée vérifie son instance avant **chaque** étape : son écran terminal suffit ensuite pour déclarer le but atteint sans IA (même si le contact n'y apparaît pas, par exemple la liste des conversations). Une recette réparée par l'IA exige en plus que l'instance soit affichée sur l'écran terminal, sinon l'IA confirme. Une variable `Secret` ne peut jamais être vérifiée : l'écran est traité comme « instance non affichée » (toujours l'IA, jamais de rejeu à l'aveugle). Un `File` est cherché par son nom de fichier. Si l'app affiche le **nom** du contact alors que la variable est son numéro, l'instance n'est pas reconnue : Atlas redemande l'IA à chaque passage sur cet écran (plus lent) et ne la rejoue jamais à l'aveugle.

**Risque résiduel (nom affiché, variable = numéro, IA muette).** La détection automatique ne peut pas reconnaître un numéro dans un en-tête qui montre un nom. Si, en plus, l'IA **ne déclare pas** `screen_instance` pour cette conversation, rien ne marque l'écran comme propre au contact : la recette est enregistrée comme **générique** et pourra être rejouée telle quelle dans la conversation que l'app rouvre d'elle-même, donc envoyer au mauvais destinataire. Passer `entity_vars=["contact"]` (CLI : `--entity contact`) réduit nettement ce risque : l'IA reçoit la consigne explicite de déclarer ces écrans. De même, quand l'écran ne montre qu'un **nom d'affichage**, Atlas ne peut pas distinguer deux contacts qui portent le même nom (deux « Maman », deux « Paul ») : le nom affiché ne prouve pas le numéro. Là aussi, `entity_vars` (l'IA vérifie l'écran) et un garde-fou côté appelant (vérifier le destinataire avant l'envoi final) limitent le risque. Pour les envois sensibles, gardez ce garde-fou.

## Fiche appareil et questions au téléphone

Atlas garde dans la base commune une **fiche par téléphone** (clé : le `device_id` de `start_run`) : modèle, fabricant, version d'Android, langue, taille d'écran et **liste des apps lançables** (package, version si connue), avec la date de mise à jour. Elle est visible sur la page web (**Appareils**) et avec `atlas devices`. Elle ne contient aucune donnée personnelle en dehors des noms de packages.

**Envoyer la fiche** : à la première observation de l'exécution, joignez `device_info` (ou appelez `atlas.update_device(device_id, info)` quand vous voulez). Les champs `None` gardent la valeur déjà connue ; `apps=None` veut dire « inconnue », `apps=[]` « aucune app ».

```python
from adb_atlas import AppInfo, DeviceInfo

info = DeviceInfo(
    model="Redmi 9A", manufacturer="Xiaomi", android_version="10", locale="fr-FR",
    screen_size=(720, 1600),
    apps=[AppInfo(package="com.whatsapp"), AppInfo(package="com.google.android.apps.messaging")],
)
action = run.next_step(Observation(…, device_info=info))   # 1re observation seulement
atlas.device("emulator-5554")                              # la fiche stockée (dict), ou None
```

Les apps lançables s'obtiennent avec `adb shell cmd package query-activities --brief -a android.intent.action.MAIN -c android.intent.category.LAUNCHER` (lignes `package/activité`), à défaut `pm list packages` (apps tierces de `pm list packages -3` en premier, pour qu'elles ne soient pas coupées par la limite de 300). Le pilote de test le fait avec `AdbDriver.device_info()`.

**Règle des apps installées** : l'IA reçoit la liste des packages (triée, 300 au plus) et doit **ouvrir l'app visée avec `launch_app`** plutôt que la chercher sur l'écran d'accueil ou dans le tiroir d'apps. Un `launch_app` vers un package absent de la liste connue est refusé : l'IA est relancée une fois (« package not installed »), puis l'exécution échoue. Si la liste est inconnue ou vide, aucun contrôle.

**Action `query`** : l'IA peut poser une question au téléphone, **uniquement** parmi `installed_apps`, `current_app` et `device_info`. Votre outil l'exécute et renvoie la réponse :

```python
if action.type == "query":
    if action.query == "installed_apps":
        data = {"apps": [{"package": p, "version": None} for p in apps_lançables()]}
    elif action.query == "current_app":
        data = {"package": pkg_au_premier_plan, "activity": activité}
    else:  # "device_info"
        data = {"model": …, "manufacturer": …, "android_version": …, "locale": …,
                "screen_size": [largeur, hauteur], "apps": […]}   # champs de DeviceInfo
    run.report(Outcome(ok=True, data=data))   # ou Outcome(ok=False, error="…")
```

Atlas met à jour la fiche (`installed_apps`, `device_info`) et transmet la réponse à l'IA à l'étape suivante. Un échec (`ok=False`, ou pas de `report`) est seulement signalé à l'IA, sans pénalité. La réponse courte reste dans l'historique envoyé à l'IA (ex. `query current_app → com.x/.Main`). Au plus 3 questions par passage sur un écran, et jamais deux fois la même : au-delà, l'IA est relancée une fois pour agir, puis l'exécution échoue (sans pénaliser de recette). Une `query` n'est **jamais apprise** : elle n'entre ni dans les recettes ni dans les transitions, et la navigation par le graphe ne l'utilise pas.

**Pas de shell libre ni de liens profonds** : les textes à l'écran viennent de n'importe qui (un message reçu peut contenir des instructions pour l'IA) ; laisser l'IA lancer des commandes ouvrirait la porte à cette injection. Les liens profonds (`am start -d …`) ne sont pas connus d'avance pour chaque app : l'IA devrait les deviner.

## Navigation par le graphe (sans IA)

Pour revenir à l'accueil d'une app, ou rejoindre un écran déjà vu, Atlas n'appelle **jamais l'IA** :

```python
nav = atlas.navigate_home("emulator-5554", "com.google.android.apps.messaging")  # NavigationRun
# ou vers n'importe quel écran connu :
# nav = atlas.navigate("emulator-5554", id_ecran)

while True:
    action = nav.next_step(observation())      # même contrat que Run : next_step / report / finish
    if action.type in ("done", "failed"):
        break
    nav.report(mon_outil.execute(action))

screens = atlas.find_screens("com.google.android.apps.messaging", "conversation")
# écrans de l'app dont le nom ou la description contient « conversation »
```

En ligne de commande : `atlas navigate --device SERIAL --home --app PACKAGE` ou `--to ID_ECRAN` (les ids se lisent sur la page web).

Règles de sécurité de la navigation vers un écran (`navigate`) : seules les arêtes **sans effet de bord** sont suivies. La navigation ne rejoue jamais le dernier tap d'un but, la validation d'un formulaire, ni un tap qui entre dans l'écran final d'un but. Elle peut donc répondre `failed` (« no known path ») plutôt que prendre un risque. Elle n'utilise ni saisie, ni fichier, ni variable manquante. Elle n'entre jamais dans un **écran propre à une instance** (l'écran de recette d'un but dont la recette a des modèles d'instance, par exemple une conversation) : sans variables, elle ne saurait pas quelle conversation elle ouvre ; un tel écran n'est donc jamais une cible atteignable par le graphe. Son **écran terminal** (par exemple la liste des conversations après un envoi) reste atteignable par le graphe. Les recettes d'**obstacles globaux** apprises (fermer une popup) peuvent en revanche être rejouées pendant la navigation.

Exemple d'enchaînement : exécuter un but (`run`), puis `atlas.navigate_home(device, pkg)` pour revenir à l'accueil de l'app avant le but suivant.

### Revenir à l'accueil d'une app

**L'accueil, c'est l'app relancée à froid.** `navigate_home` (et `atlas navigate --home --app PACKAGE`) :

1. émet d'abord, **une seule fois** par navigation, un `launch_app` à froid (`action.cold = True`) : l'app est arrêtée puis relancée. **Cela remet l'app à zéro** (un brouillon en cours peut être perdu) ;
2. ferme ensuite les **obstacles globaux connus** par leur recette (popup de démarrage, dialogue de permission système, demande d'app SMS par défaut) ;
3. répond `done` dès que l'écran affiché appartient à l'app et n'est pas un obstacle, qu'il soit connu ou non.

Si l'écran reste dans une autre app, ou reste un obstacle impossible à fermer, pendant `loop_threshold` observations, la navigation échoue (« home not reached »). Aucun écran connu n'est nécessaire, et aucun marquage « accueil » n'est utilisé. Le lancement à froid n'existe que pour aller à l'accueil : la navigation vers un autre écran (`navigate`) ne s'en sert jamais, et Atlas n'en décide jamais dans la recette d'un but (une étape `launch_app` apprise garde sa valeur `cold`).

### Marquage « accueil » (informatif)

Le marquage ci-dessous sert seulement à l'affichage (page web, `atlas screens`) ; la navigation ne s'en sert pas.

- à chaque réponse, l'IA dit si l'écran est l'**écran principal de l'app** (`is_app_home` : celui qu'affiche un lancement à froid, liste principale, fil, tableau de bord ; jamais un détail, une conversation, un formulaire ou une popup). L'écran est alors marqué « accueil » (🏠 sur la page web). Ce marquage est **définitif** : un « non » ultérieur de l'IA ne l'enlève pas. Un marquage erroné s'enlève à la main : `atlas screens --app PACKAGE --unset-home ID` (ou `atlas.store.set_screen_home(id_ecran, False)`). Un écran déjà enregistré comme obstacle, ou propre à une instance (une conversation), n'est jamais marqué ; si un écran marqué devient plus tard propre à une instance, son marquage est ignoré (choix de l'écran affiché, arbre web) ;
- **Atlas existants** : les écrans appris avant ce marquage n'en ont aucun ; l'affichage choisit alors la cible des `launch_app` (voir ci-dessous). Cela ne change rien à `navigate_home`, qui relance toujours l'app à froid. Pour marquer un écran à la main : `atlas screens --app PACKAGE --set-home ID` ;
- `atlas.home_screen(pkg)` choisit un écran marqué « accueil » (le plus vu, puis le plus ancien) ; à défaut, la cible la plus fréquente des `launch_app`, puis le premier écran connu. L'arbre de la page web part du même écran.

## Ligne de commande

Le CLI est un petit outil de test qui pilote un vrai téléphone via `uiautomator2` ; en production, c'est votre outil qui exécute les actions.

```bash
# Un but sur le téléphone (--var k=v ; k=@/chemin envoie un fichier ; @@ pour un @ littéral)
uv run atlas run --device SERIAL --goal "Envoyer {message} à {contact}" \
    --var contact=Paul --var message=Salut --app com.google.android.apps.messaging
uv run atlas run --device SERIAL --goal "Poster {photo} avec la description {description}" \
    --var photo=@/chemin/plage.jpg --var description=Vacances
uv run atlas run --device SERIAL --goal "Se connecter" --var login=moi --secret password=…
# --entity : variable qui désigne une entité (contact, profil…), répétable
uv run atlas run --device SERIAL --goal "Envoyer {message} à {contact}" \
    --var contact=0612345678 --var message=Salut --entity contact
# --resolvable nom:type[:description] (répétable) ; --ask demande la valeur dans le terminal
# (saisie masquée pour un secret, choix numérotés pour `choice`)
uv run atlas run --device SERIAL --goal "Se connecter" --var login=moi \
    --resolvable "otp_email:otp_email:code reçu par e-mail" --ask
# --generate nom[:type[:indice]] (répétable ; type text, password ou code) : variables
# créées par Atlas, affichées à la fin (secrets en *** sauf avec --reveal-generated)
uv run atlas run --device SERIAL --goal "Créer un compte" --app com.example.app \
    --generate "pseudo:text:8 à 20 caractères" --generate mdp:password

# Revenir à l'accueil (relance à froid de l'app) ou rejoindre un écran connu, sans IA
uv run atlas navigate --device SERIAL --home --app com.google.android.apps.messaging
uv run atlas navigate --device SERIAL --to 42

# Écrans connus d'une app : id, nom, 🏠 accueil (informatif), obstacle ; corriger le marquage
uv run atlas screens --app com.google.android.apps.messaging
uv run atlas screens --app com.google.android.apps.messaging --unset-home 12 --set-home 3

# Fiches appareils stockées : id, modèle, Android, nombre d'apps, mise à jour
uv run atlas devices

# Enregistrer l'écran courant comme fixture de test (dumps/NAME.xml + screens/NAME.png)
uv run atlas record-fixture --device SERIAL --name conversation_list

uv run atlas db upgrade     # migrations
uv run atlas web            # page web en direct
uv run atlas console --device SERIAL   # console temporaire (voir plus bas)
```

Options utiles de `run` : `--max-steps N`, `--generate nom[:type[:indice]]` et `--reveal-generated` (voir « Variables créées par Atlas » ; les variables créées sont affichées à la fin, même après un échec), `--verbose` (affiche les messages d'erreur et une ligne par appel IA : résultat, durée, indice ; secrets masqués), `--app PACKAGE` (lance l'app avant, **à froid** : arrêt forcé puis lancement, pour que l'apprentissage parte de son vrai écran principal ; la ligne affichée est `launch_app PACKAGE (cold)`). `run` et `navigate` envoient la fiche du téléphone avec la première observation, et répondent aux `query` de l'IA. Avec `--ask`, une variable manquante est demandée dans le terminal (secret jamais affiché), puis l'exécution continue ; sans `--ask` (ou sans réponse), elle s'arrête avec le code 2. Codes de sortie : 0 réussi, 1 échec, 2 variable manquante, 130 Ctrl-C. Une erreur inattendue (exception du pilote, du téléphone…) termine l'exécution en `failed` (code 1) ; seuls la variable manquante et Ctrl-C la terminent en `aborted`.

## Page web

```bash
uv run atlas web                      # http://127.0.0.1:8765
uv run atlas web --host 127.0.0.1 --port 8765
```

Vue en direct, en lecture seule : arbre des apps, écrans, recettes, exécutions et étapes, fiches des appareils (apps lançables). Sans ressource externe. Sur PostgreSQL elle utilise LISTEN (connexion directe ou de session) ; sur SQLite elle interroge périodiquement. Pour la voir bouger : `uv run python scripts/demo_seed.py` sur la même base.

**Journal des appels IA.** La page d'une exécution (`/runs/<id>`) montre, intercalés avec les étapes, chaque appel à l'IA : modèle, durée, indice envoyé (boucle, échec d'exécution…), résultat (`ok`, `invalid` = réponse inutilisable donc redemandée, `error` = l'IA n'a pas répondu), la requête résumée (but, variables, historique, éléments de l'écran dans un bloc dépliable), chaque réponse brute de l'IA avec ses erreurs, et la recette finale, avec l'écran « propre à » déclaré par l'IA (`screen_instance` : modèle et numéro d'élément). Elle se met à jour en direct. Les valeurs `Secret` sont remplacées par `***` partout avant stockage (y compris si l'IA les répète, et sous leur forme échappée JSON) : journal IA, raison des étapes (y compris erreur de l'IA et motif d'impossibilité), erreur d'exécution, nom et description des écrans. L'écriture du journal est « au mieux » : un échec d'écriture est signalé dans les logs et ne change jamais le déroulement de l'exécution ; la capture n'est jamais stockée dans ce journal (seulement « capture : oui/non »). Les réponses brutes sont tronquées à 20 ko, les erreurs à 2 ko. La liste des exécutions affiche le nombre d'appels IA de chacune.

**Écoute sur 127.0.0.1 par défaut.** Il n'y a pas d'authentification : n'exposez pas la page (`--host 0.0.0.0` affiche un avertissement). Chaque requête doit viser l'hôte et le port d'écoute (en-tête Host ; n'importe quelle adresse IP si la page écoute sur toutes les interfaces) : si vous servez `create_app` vous-même, passez-lui `host=` et `port=`. Les captures stockées en base peuvent contenir des **données personnelles** (messages, contacts…).

## Console temporaire

```bash
uv run atlas console --device SERIAL                  # http://127.0.0.1:8766
uv run atlas console --device SERIAL --port 8766 --web-url http://127.0.0.1:8765
```

Petite page pour lancer un but sans ligne de commande : but (avec `{variables}`), app à lancer à froid (optionnel, comme `--app`), variables d'entité (optionnel), variables à générer (optionnel, `nom[:type[:indice]]` séparées par des virgules, comme `--generate`), étapes max (1 à 500, comme `--max-steps` ; 100 si le champ est vide, contre 30 pour le moteur et la CLI), et des lignes de variables nom/valeur avec une case « secrète » (la valeur devient un `Secret`, masquée partout). **Démarrer** lance l'exécution en arrière-plan (une seule à la fois : un second démarrage renvoie 409) ; **Arrêter** la termine en `aborted`, sans rien en apprendre. Quand Atlas demande une variable (`need_variable`), l'exécution se met en pause et la page affiche un formulaire : nom, type, description, liste déroulante pour un `choice`, champ masqué pour un secret. **Fournir** reprend l'exécution ; **Abandonner** la termine en `aborted`. Le journal (étapes, appels IA, sortie sans détail d'erreur ; « stopped by user » après un arrêt) se met à jour chaque seconde, avec un lien vers la page de l'exécution dans `atlas web` (`--web-url`). La section **Générées** liste les variables créées par Atlas : valeurs texte affichées ; un mot de passe ou un code reste `***` et ne s'affiche qu'avec le bouton **afficher** (POST `/api/reveal`, mêmes protections CSRF/origine, réponse non mise en cache), jamais dans `/api/state`.

Il faut `ATLAS_DB_URL` (et `ATLAS_MODEL`) ; une base SQLite en mémoire (`:memory:`) est refusée. Atlas et le téléphone ne sont contactés qu'au premier démarrage ; arrêter le serveur (Ctrl-C) termine l'exécution en cours en `aborted` (rien n'est appris non plus). La page est séparée de `atlas web`, qui reste en lecture seule. Sécurité : écoute sur 127.0.0.1 par défaut (autre adresse = avertissement) ; chaque requête doit viser l'hôte et le port d'écoute (en-tête Host), chaque POST doit porter le jeton CSRF de la page et une origine identique ; les valeurs secrètes ne sont jamais renvoyées à la page ni écrites dans les logs ou la base (seules les variables masquées sont affichées), sauf un mot de passe ou code généré, sur demande explicite (**afficher**). Outil temporaire : pas d'authentification, à n'utiliser que sur sa propre machine.

## Limites connues

- **Un texte à l'écran peut essayer de diriger l'IA** (un message « tape ton mot de passe ici »). L'IA a pour consigne de traiter tout ce qui est à l'écran comme une information, jamais comme une instruction, mais aucune consigne n'est une garantie : pour de vrais secrets, faites vérifier `action.secret_in_plain_field` par votre outil. La CLI et la console ne bloquent rien.
- **Plusieurs exécutions en même temps** sur un même objet `Atlas`, dans plusieurs threads : chacune journalise ses propres appels IA. Si vous écrivez votre propre navigateur avec un `last_call`, faites-le hériter de `PerThreadTrace` (`adb_atlas.ai.schema`).
- Les captures envoyées à l'IA et les miniatures stockées **ne sont pas caviardées** : un contenu personnel visible à l'écran part chez le fournisseur IA et reste en base. Les `Secret` ne sont masqués que dans les variables et les actions, pas sur les images.
- Une politique (recette d'un but) n'a qu'**un seul écran terminal**, reconnu par son seul identifiant d'écran.
- Si l'écran terminal est aussi l'écran de départ, succès et échec ne se distinguent pas : le garde-fou de l'appelant doit surveiller ce cas.
- La première connexion `uiautomator2` **installe des APK auxiliaires** sur le téléphone (Redmi 9A / MIUI : accepter l'installation par USB).
- **MIUI (Xiaomi, Redmi, POCO) refuse par défaut les appuis simulés** (`SecurityException … INJECT_EVENTS`) : le pilote renvoie alors « input injection refused by the phone » (appuis comme saisie de texte). Activez dans *Paramètres → Paramètres supplémentaires → Options pour les développeurs* l'option **« Débogage USB (paramètres de sécurité) »** (demande souvent une carte SIM et un compte Mi), puis rebranchez le téléphone.
- **Observation du téléphone** (`AdbDriver`) : dump et capture montrent le même moment (un second dump est fait après la capture ; si l'écran a changé entre les deux, il est observé à nouveau). Après un lancement, une app qui n'affiche encore que des conteneurs vides est attendue 12 s au plus.
- **« execution keeps failing »** : si la même action (même type, même sélecteur, mêmes coordonnées) échoue à l'exécution 3 fois de suite, Atlas termine l'exécution en `failed` avec ce motif suivi du début de l'erreur, au lieu de reproposer l'action jusqu'à `max_steps`. Il faut corriger la cause côté téléphone (permission, écran verrouillé, réglage MIUI ci-dessus…) puis relancer.
- `ATLAS_MODEL` doit porter le **préfixe du fournisseur** (`mistral/…`, `gemini/…`) : sans lui, LiteLLM ne sait pas qui appeler et l'appel échoue.
- `--secret k=v` (CLI) laisse la valeur dans l'**historique du shell** et dans la liste des processus (`ps`) : pour de vrais secrets, préférez l'API Python avec une valeur lue dans une variable d'environnement (`Secret(os.environ["MOT_DE_PASSE"])`) ; en CLI, `--secret password="$MOT_DE_PASSE"` évite l'historique mais pas `ps`.
- Pour valider Atlas sur votre propre téléphone, suivez [docs/e2e-checklist.fr.md](e2e-checklist.fr.md). Pour les tests automatiques, lancez `uv run pytest` (ceux de PostgreSQL sont sautés sans `ATLAS_TEST_PG_URL`). Ils utilisent des dumps enregistrés et des doublures.
