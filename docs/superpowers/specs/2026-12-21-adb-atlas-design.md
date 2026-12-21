# ADB Atlas — Document de conception

Date : 2026-12-21 · Statut : validé le 2026-12-21

## 1. Intention

ADB Atlas est le **cerveau de navigation** d'un outil qui pilote des téléphones Android par ADB.
L'outil appelant lui donne un **but** (« envoyer `{message}` à `{contact}` ») et des **variables**,
plus ce qu'il voit à l'écran (dump UI Automator + capture). Atlas répond par **la prochaine action**
à exécuter.

Exemples de buts : « Envoyer `{message}` à `{contact}` », « Poster `{photo}` avec la description
`{description}` », « Réserver un créneau le `{date}` »… Atlas n'est lié à aucun type de tâche : les
variables disponibles peuvent être du texte, des secrets ou des fichiers (photo, vidéo, document).

- Si l'écran est connu et qu'une action a déjà été apprise pour ce but, Atlas la rejoue **sans IA**.
- Si l'écran est inconnu, ou si le téléphone est bloqué (popup, écran inattendu), Atlas demande
  à une IA « voilà l'écran, voilà le but et les données dispo, que faire ? » et renvoie sa réponse.
- Chaque étape réussie est **apprise** et stockée dans un **atlas** commun : un graphe des écrans
  et des transitions, par app, consultable en direct sur une page web en vue arbre.

**Pourquoi :** avoir une base de fonctionnement ADB réutilisable dans n'importe quel projet, qui
devient de moins en moins dépendante de l'IA (et donc plus rapide et moins chère) à mesure qu'elle
apprend, et qui marche sur n'importe quelle app et avec n'importe quel fournisseur d'IA.

## 2. Objectifs, non-objectifs, anti-objectifs

**Objectifs**
- Bibliothèque Python importable directement dans un autre projet (pas de serveur obligatoire).
- Contrat d'interface clair et typé entre l'outil appelant et Atlas.
- IA interchangeable : Mistral, Gemini, OpenAI, Anthropic, modèles locaux (Ollama)… par simple config.
- Fonctionne sur n'importe quelle app Android.
- Atlas commun à tous les téléphones et tous les projets (une base partagée).
- Plusieurs téléphones en parallèle (plusieurs process/threads écrivant dans la même base).
- Page web live pour visualiser l'atlas (arbre des écrans par app) et les exécutions en cours.
- Un petit pilote ADB et une CLI pour tester Atlas de bout en bout tout seul.

**Non-objectifs (v1)**
- **Garde-fous** sur les actions sensibles (envoyer, payer, supprimer) : c'est le rôle de l'outil
  appelant. Atlas trouve et apprend le chemin, il ne juge pas.
- Exécuter les actions en production : c'est l'outil appelant qui pilote ADB.
- API HTTP pour piloter Atlas à distance (option B, écartée pour l'instant ; voir §4).
- iOS.
- Reconnaître que deux formulations différentes désignent le même but (voir §6.3).
- Authentification / multi-utilisateurs sur la page web.

**Anti-objectifs (échec même si « ça marche »)**
- Appeler l'IA à chaque étape sur des écrans déjà connus.
- Rejouer indéfiniment une action apprise qui ne marche plus.
- Être lié à un fournisseur d'IA particulier.
- Apprendre des valeurs en dur (« taper Paul ») au lieu de modèles (« taper `{contact}` »).

## 3. Contraintes

- Langage : **Python** (l'écosystème UI Automator est en Python ; décision de Maxence : « au plus simple »).
- Base commune : **PostgreSQL**. v1 : instance **locale via Docker Compose** (rien n'existe encore) ;
  le schéma reste compatible Supabase pour plus tard (connexion directe requise pour la page live).
  SQLite accepté pour les tests unitaires.
- **Agnostique de la langue** : un téléphone en anglais doit profiter de ce qu'a appris un téléphone
  en français (voir §5.2 et §5.9).
- Dépôt **GitHub privé** sur le compte `didux123`, nommé `adb-atlas`.
- Les clés d'IA et l'URL de la base viennent de la config / variables d'environnement, jamais du code.

## 4. Approches envisagées

| | A. Bibliothèque + base commune (**retenue**) | B. Service Atlas central (API HTTP) |
|---|---|---|
| Intégration | `import adb_atlas` dans l'outil | appels HTTP |
| Base | chaque process se connecte à la même PostgreSQL | seul le service s'y connecte |
| Clés IA | dans chaque projet | centralisées |
| Coût | aucun serveur à faire tourner | un serveur permanent, un aller-retour réseau par étape |

**Choix : A.** Maxence veut l'intégrer directement dans le code ; B fait beaucoup d'appels réseau.
Le contrat est défini en modèles typés (Pydantic → JSON Schema) pour pouvoir emballer la même
bibliothèque dans une API plus tard sans rien casser.

## 5. Architecture

```
adb_atlas/
  contract.py      # modèles Pydantic du contrat (Observation, Action, StepResult…)
  atlas.py         # point d'entrée : Atlas, Run
  screen/
    parse.py       # dump XML UI Automator → arbre d'éléments normalisé
    fingerprint.py # empreinte structurelle + similarité
  knowledge/
    store.py       # accès base (SQLAlchemy), upserts concurrents
    models.py      # tables
  ai/
    navigator.py   # construit le prompt, appelle l'IA, valide la réponse
    providers.py   # wrapper agnostique (LiteLLM)
  drivers/
    adb.py         # pilote ADB de test (dump, capture, tap, texte, swipe, back)
  web/
    app.py         # page web live (FastAPI + SSE)
  cli.py           # `atlas run`, `atlas web`, `atlas db upgrade`
```

### 5.1 Contrat d'interface

```python
atlas = Atlas.from_env()            # ou Atlas(db_url=..., model="mistral/mistral-large-latest")

run = atlas.start_run(
    device_id="emulator-5554",       # identifiant libre fourni par l'appelant
    goal="Envoyer {message} à {contact}",   # modèle de but, stable entre exécutions
    variables={"contact": "Paul", "message": "Salut"},
    # autre exemple :
    # goal="Poster {photo} avec la description {description}",
    # variables={"photo": File("/chemin/local/plage.jpg"), "description": "Vacances"},
)

while True:
    obs = Observation(
        ui_dump=xml_str,              # sortie de `uiautomator dump`
        screenshot=png_bytes,         # optionnel mais recommandé
        package="com.google.android.apps.messaging",
        activity=".ui.ConversationListActivity",   # optionnel (dumpsys)
        screen_size=(1080, 2400),
    )
    action = run.next_step(obs)
    if action.type in ("done", "failed"):
        break
    outcome = mon_outil.execute(action)          # l'appelant exécute
    run.report(outcome)                          # succès/erreur d'exécution

run.finish("done" | "aborted" | "failed")       # optionnel si Atlas a déjà renvoyé done/failed
```

`finish("aborted")` : l'appelant s'arrête de lui-même (son garde-fou bloque l'envoi final, annulation…).
Toutes les étapes **exécutées** de l'exécution sont validées comme apprises ; la dernière action
proposée mais non exécutée n'est pas validée. `finish("done")` permet aussi à l'appelant de déclarer
lui-même le but atteint. Une exécution jamais terminée (crash) expire après un délai et n'est pas validée.

`Action` :
```
type        : tap | long_press | type_text | swipe | back | home | launch_app | wait
              | push_file | need_variable | done | failed
target      : { selector: {resource_id?, text?, content_desc?, class?, index_in_parent?},
                bounds: [x1,y1,x2,y2],        # coordonnées résolues sur l'écran courant
                rel_point: [x,y] }            # secours en coordonnées relatives (0–1)
text        : texte final à taper, variables déjà résolues
package     : pour launch_app
direction   : pour swipe
file        : pour push_file : quelle variable fichier envoyer sur le téléphone
missing     : pour need_variable : nom et description de l'info manquante
source      : "atlas" | "ai"
screen_id   : id de l'écran reconnu
confidence  : 0–1
reason      : explication courte (utile pour les logs et la page web)
```

L'apprentissage se fait à l'étape suivante : quand `next_step` reçoit la nouvelle observation, Atlas
sait quelle action a mené de l'écran précédent à celui-ci et enregistre la transition. `report()`
sert à signaler un échec d'exécution (élément introuvable, exception ADB).

**Types de variables** : texte (`str`), `Secret(...)` (voir §5.8), `File(chemin_local, mime?)`.
- `push_file` : Atlas demande à l'appelant de copier le fichier sur le téléphone (ex. dans
  `/sdcard/Pictures/`) et de déclencher l'indexation média, pour qu'il apparaisse **en premier**
  dans la galerie / le sélecteur. La recette apprise peut alors dire « choisir le premier élément
  du sélecteur », ce qui marche quel que soit le fichier. Atlas le demande avant d'ouvrir le
  sélecteur ; le pilote de test sait l'exécuter.
- `need_variable` : l'écran exige une info que l'appelant n'a pas fournie (ex. un lieu, une
  catégorie obligatoire). Atlas rend la main avec le nom et la description de l'info ; l'appelant
  peut relancer avec la variable en plus, ou abandonner. Les champs facultatifs sont laissés vides.

`done` : but atteint (l'IA le déclare, ou l'écran courant est un écran terminal connu pour ce but).
`failed` : nombre maximal d'étapes dépassé, ou l'IA déclare le but impossible (raison fournie).

### 5.2 Reconnaissance d'écran (empreinte)

À partir du dump UI Automator :
1. Supprimer les nœuds de `com.android.systemui` (barre d'état, notifications).
2. Pour chaque nœud, garder la signature `(class, resource-id, clickable, editable, scrollable,
   checkable)` et sa position relative dans l'arbre. **Ignorer `text` et `content-desc`** (traduits
   selon la langue) ainsi que les `bounds` exacts ; une géométrie grossière (zone de l'écran en
   grille 3×3) aide à distinguer les écrans sans `resource-id` (apps Compose).
3. Dans les conteneurs défilants (RecyclerView, ListView…), réduire les enfants répétés à un seul
   gabarit (3 ou 30 conversations = même écran).
4. Empreinte = hash de l'arbre normalisé, préfixé par `package` (+ `activity` si fournie).
5. Si pas de correspondance exacte : similarité (Jaccard sur l'ensemble des chemins structurels)
   avec les écrans du même package/activité ; au-dessus d'un seuil (≈ 0,85, réglable), on considère
   que c'est le même écran et on enrichit ses variantes.

**Apps sans arbre exploitable** (jeux, Flutter, WebView opaques) : si le dump contient trop peu
d'éléments, on bascule sur un hash perceptuel de la capture pour l'identité, et l'IA reçoit la
capture ; ses actions sont alors en coordonnées relatives, avec une confiance plus basse.

### 5.3 Ce que l'IA reçoit et renvoie

**Entrée** : le but et les variables (nom, type ; valeur pour le texte, nom de fichier et type
MIME pour les fichiers, rien pour les secrets), la liste compacte des éléments indexés
(`#idx class text desc id bounds clickable editable`), la capture si le modèle gère les images,
l'historique des actions de cette exécution, et le nom de l'écran précédent.

**Sortie** (JSON validé par Pydantic, une relance si invalide) :
```
screen_name        : "Messages — liste des conversations"
screen_description : courte description
is_obstacle        : true si popup / écran parasite à franchir quel que soit le but
actions            : liste ordonnée des actions à faire SUR CET ÉCRAN pour avancer vers le but :
                     remplir chaque champ avec la bonne variable, cocher ce qu'il faut, puis
                     l'action qui valide/quitte l'écran. Chaque action :
                     { type, element_index | rel_point, text_template, direction?, package?,
                       field_role? }   # field_role ex. destinataire, corps du message
goal_reached       : bool
impossible_reason  : string | null
```
`text_template` utilise les variables (`{contact}`), jamais leurs valeurs : Atlas vérifie que la
valeur tapée correspond à un modèle et rejette sinon (une relance demandant d'utiliser les variables).
Les sélecteurs qui contiennent une valeur de variable (ex. taper sur le résultat « Paul ») sont
eux aussi stockés en modèle (`text: "{contact}"`).

### 5.4 Ce qui est appris (base commune)

Tables (noms indicatifs) :
- `apps` : package, nom, versions vues.
- `screens` : id, package, activity, empreinte, variantes, nom et description (donnés par l'IA),
  `is_obstacle`, miniature JPEG de la capture, éléments résumés, première/dernière vue, compteur.
- `policies` : *(but, écran) → **recette** : liste ordonnée d'actions modèles pour cet écran*
  (remplir tous les champs puis valider). Portée `goal` (propre à un modèle de but) ou
  `global` (obstacles : « fermer la popup » vaut pour tous les buts). Compteurs succès/échec, source.
- `transitions` : écran départ → écran arrivée via une action modèle, compteurs. Sert au graphe
  et à la vue arbre.
- `goal_terminals` : écrans où un but a été déclaré atteint.
- `runs` et `run_steps` : historique des exécutions (appareil, but, variables, chaque étape avec
  source atlas/ia, résultat). Alimente la page live.

**Règles de rejeu**
- Une policy est rejouée si l'écran est reconnu et que la policy a plus de succès que d'échecs
  récents. Sinon, on consulte l'IA.
- Une policy est **comptée en échec** si l'exécution échoue (`report`) ou si l'écran ne change pas
  alors qu'il le devrait. Après 2 échecs consécutifs, elle est désactivée et l'IA est reconsultée ;
  la nouvelle réponse remplace l'ancienne.
- Une policy est **comptée en succès** quand l'exécution qui la contient se termine en `done`.
  Les actions d'une exécution `failed` ne sont pas confirmées.
- Garde-fou de boucle : si le même écran revient N fois de suite (défaut 3) dans une exécution,
  Atlas consulte l'IA en lui signalant la boucle ; plafond d'étapes par exécution (défaut 30).

**Concurrence** : contrainte d'unicité sur l'empreinte + upsert, pour que deux téléphones qui
découvrent le même écran en même temps n'en créent pas deux.

### 5.5 IA agnostique

Via **LiteLLM** : le modèle est une chaîne de config (`mistral/mistral-large-latest`,
`gemini/gemini-2.5-pro`, `openai/gpt-…`, `anthropic/claude-…`, `ollama/…`). Clés via les
variables d'environnement standard de chaque fournisseur. Option : un modèle texte seul est
accepté (on n'envoie alors pas la capture). Une interface `Navigator` permet de brancher autre
chose que LiteLLM si besoin.

### 5.6 Page web live

`atlas web` lance un serveur local (FastAPI, `127.0.0.1` par défaut — la base contient des
captures potentiellement personnelles).
- **Vue arbre par app** : racine = écran d'entrée de l'app ; arbre couvrant obtenu par parcours
  en largeur du graphe des transitions ; les retours vers un écran déjà affiché apparaissent comme
  liens, pas comme doublons. Les obstacles sont marqués.
- **Fiche écran** : miniature, nom, éléments, policies (par but), transitions entrantes/sortantes.
- **Exécutions en cours** : flux des étapes par appareil, source atlas/IA.
- **Live** : mises à jour poussées par SSE, alimentées par `LISTEN/NOTIFY` PostgreSQL (repli
  par interrogation périodique avec SQLite).

### 5.7 Pilote de test et CLI

- `drivers/adb.py` : dump (`uiautomator dump`), capture (`screencap`), activité courante
  (`dumpsys`), exécution des `Action` (tap par sélecteur puis par bounds, saisie de texte avec
  gestion des caractères spéciaux, swipe, back, home, lancement d'app). Bibliothèque
  `uiautomator2` ou commandes `adb` brutes : au choix du builder.
- `atlas run --device <serial> --goal "Envoyer {message} à {contact}" --var contact=Paul --var message=Salut`
- `atlas web`, `atlas db upgrade` (migrations Alembic).

### 5.8 Précisions issues de la relecture (choix de Claude, à vérifier)

- **Plusieurs actions sur le même écran / formulaires** (décision de Maxence : « donner tout ce
  qu'il faut pour remplir la page ») : l'IA renvoie en une fois la **recette complète de l'écran**
  (tous les champs à remplir avec quelle variable, puis l'action de validation). Atlas la stocke
  et la sert **une action à la fois** à l'appelant (le contrat ne change pas). Entre deux actions,
  Atlas vérifie l'écran : s'il a changé de façon inattendue (popup, erreur), il interrompt la
  recette et réévalue. La progression dans la recette est suivie avec un **état local** (champs
  vides/remplis, boutons activés/désactivés, cases cochées) et le rang dans la visite courante.
  La règle « l'écran n'a pas changé » compare l'empreinte **et** l'état local.
- **But atteint** : plutôt qu'un écran terminal, on marque la policy qui a terminé le but
  (`completes_goal`). Au rejeu, une fois cette action exécutée avec succès, `next_step` renvoie `done`.
- **Variables secrètes** : `variables` accepte `{"code": Secret("1234")}`. L'IA ne voit que le nom,
  la valeur n'est jamais stockée (masquée dans `runs`), elle n'est résolue qu'au moment de `type_text`.
- **Écrans transitoires** : le contrat demande à l'appelant d'observer un écran stabilisé (le pilote
  de test attend l'inactivité UI). En plus, si le dump est dominé par un indicateur de chargement
  ou si l'IA répond « chargement », Atlas renvoie `wait` et n'enregistre pas l'écran.

### 5.9 Agnosticisme de la langue (décision de Maxence : « si possible »)

- Les écrans portent la **langue** et la **version de l'app** observées (fournies dans
  `Observation`, ou lues par le pilote via `getprop` / `dumpsys package`), à titre informatif.
- Ordre de préférence des sélecteurs stockés : `resource-id` → chemin structurel (classe + rang
  parmi les frères sous un ancêtre identifié) → `content-desc` / `text` (marqués avec leur langue).
- Au rejeu, si seul un sélecteur textuel existe et que la langue diffère, Atlas tente le chemin
  structurel ; s'il ne résout rien, il reconsulte l'IA pour cet écran et ajoute un sélecteur pour la
  nouvelle langue au lieu de créer un écran en double.
- **Limite connue** : sur des apps sans `resource-id` et à structure très répétitive, deux écrans
  différents peuvent avoir la même empreinte ; la similarité géométrique et le nom d'activité
  limitent le risque, et la page web permet de repérer ces collisions.

### 5.10 Fiche appareil et commandes en liste fermée (ajout du 2026-12-21, décision de Maxence)

- **Fiche appareil dans la base commune** : pour chaque téléphone (`device_id`), Atlas garde
  modèle, fabricant, version d'Android, langue, taille d'écran et **liste des apps lançables**
  (package, version si connue), avec la date de mise à jour. Visible sur la page web.
- **L'IA reçoit la liste des apps installées** et doit **préférer `launch_app`** (package de la
  liste) à toute recherche sur l'écran d'accueil quand l'app visée n'est pas au premier plan.
  Un `launch_app` vers un package absent de la liste connue est refusé (relance de l'IA).
- **Questions au téléphone, en liste fermée** : nouvelle action `query` (`installed_apps`,
  `current_app`, `device_info`). L'appelant exécute et renvoie le résultat via
  `run.report(Outcome(ok=True, data=...))` ; Atlas met à jour la fiche appareil et transmet la
  réponse à l'IA à l'étape suivante.
- **Pas de shell libre ni de liens profonds** : les textes à l'écran viennent de n'importe qui
  (risque d'injection) et les liens profonds ne sont pas connus.

## 6. Décisions prises

1. Atlas décide, l'appelant exécute (sauf pilote de test).
2. Base commune PostgreSQL, partagée par tous les projets et téléphones.
3. **Modèle de but stable fourni par l'appelant** : `"Envoyer {message} à {contact}"` est la clé de
   l'apprentissage. Deux formulations différentes = deux buts différents en v1. *(Choix de Claude :
   le plus simple et prévisible ; un rapprochement sémantique des buts pourra venir plus tard.)*
4. Actions apprises en modèles avec variables, cibles stockées en sélecteurs (pas en coordonnées).
5. Un appel IA par **écran** : l'IA renvoie la recette complète de l'écran courant (pas un plan de
   tout le parcours). L'écran suivant fera l'objet d'un nouvel appel s'il est inconnu.
6. `run.finish("aborted")` valide les étapes exécutées (le garde-fou de l'appelant ne bloque pas
   l'apprentissage).

## 7. Laissé au builder

- Choix des bibliothèques exactes (uiautomator2 vs adb brut, frontend de la page web, graphe JS).
- Format précis du prompt et seuils (similarité, échecs, étapes), tant qu'ils sont réglables.
- Outillage : uv, pytest, ruff, Alembic ; tests sur des dumps XML enregistrés (fixtures) et
  une IA factice déterministe. Aucun téléphone n'est branché au départ : tout doit être testable
  sans appareil. Les essais de bout en bout (Google Messages : envoyer un SMS ; puis une app
  tierce) se feront quand Maxence branchera son téléphone, et serviront aussi à enregistrer de
  vraies fixtures.
- Stockage des miniatures (bytea en base suffit en v1).
