# Validation sur téléphone réel

[English](e2e-checklist.md) · **Français**

À faire quand le téléphone est branché (Redmi 9A, MIUI, Android 11, langue anglaise au départ). Cocher chaque case ; noter tout écart.

## 0. Préparation

- [ ] Je consens à l'installation par `uiautomator2` d'APK auxiliaires sur le téléphone (première connexion). Sur MIUI : activer « Débogage USB » **et** « Installer via USB » / « Débogage USB (paramètres de sécurité) ».
- [ ] `adb devices` liste le téléphone en `device` (pas `unauthorized`). Noter le serial : `export SERIAL=…`
- [ ] Base prête : `docker compose up -d db && uv run atlas db upgrade`
- [ ] Variables exportées : `ATLAS_DB_URL`, `ATLAS_MODEL`, la clé du fournisseur, `ATLAS_VISION`
- [ ] Terminal 2 : `uv run atlas web` ouvert sur http://127.0.0.1:8765

## 1. Fixtures

- [ ] `uv run atlas record-fixture --device $SERIAL --name NOM` sur **5 écrans** différents (ex. liste des conversations, conversation, popup, réglages, écran d'accueil du téléphone).
- [ ] Les fichiers `tests/fixtures/dumps/NOM.xml` et `tests/fixtures/screens/NOM.png` existent et la capture est lisible.

## 2. But d'envoi (Google Messages), 2 exécutions

Ouvrir Google Messages sur la liste des conversations.

- [ ] 1re exécution : `uv run atlas run --device $SERIAL --goal "Envoyer {message} à {contact}" --var contact=… --var message=… --app com.google.android.apps.messaging`. Des étapes `[ai]` apparaissent, le but se termine par `done` (Atlas reconnaît l'écran final, sans intervention). Le message est bien parti.
- [ ] La page web montre les écrans, la recette et l'exécution.
- [ ] 2e exécution (même commande) : **uniquement des étapes `[atlas]`**, aucune `[ai]`, jusqu'au dernier tap.
- [ ] 3e exécution avec un **garde-fou explicite** : un petit script (boucle de [la référence](reference.fr.md), avec `AdbDriver` de `adb_atlas.drivers.adb`) qui, au lieu d'exécuter un `tap` dont la cible (`selector.text`/`content_desc`) correspond au bouton d'envoi, appelle `run.finish("aborted")` et s'arrête. L'exécution est `aborted` sur la page web et le message n'est pas parti. (Repli : Ctrl-C avec le CLI, mais dépendant du timing ; code 130.)
- [ ] **Garde-fou** : les étapes déjà exécutées de cette exécution interrompue sont **visibles et apprises** sur la page web (écrans/transitions présents), la dernière action non exécutée ne l'est pas.

## 3. Navigation par le graphe

- [ ] Après un but de messagerie : `uv run atlas navigate --device $SERIAL --home --app com.google.android.apps.messaging` ramène à l'accueil de l'app, sans appel IA (aucun `[ai]`). Variante : `--to ID` avec un id lu sur la page web.
- [ ] Depuis un écran jamais vu / sans chemin sûr : réponse « no known path » (échec propre, code 1), pas de tap risqué.
- [ ] La navigation ne renvoie jamais le message (elle ne rejoue pas le tap final).

## 4. Langue

- [ ] Passer le téléphone en anglais si ce n'est pas déjà fait, avoir fait les points 2 et 3, puis **passer en français**, relancer le but d'envoi.
- [ ] Sur la page web, **aucun écran dupliqué** (mêmes écrans reconnus malgré la traduction) ; la 2e exécution en français reste en `[atlas]`.
- [ ] Revenir en anglais et vérifier de même.

## 5. App tierce avec fichier

- [ ] `uv run atlas run --device $SERIAL --goal "Poster {photo} avec la description {description}" --var photo=@/chemin/plage.jpg --var description=Vacances` dans une app de photos/réseau social installée.
- [ ] Atlas émet `push_file` avant le sélecteur ; la photo apparaît **en premier** dans le sélecteur et est choisie.
- [ ] Si une info manque : `need_variable` s'affiche (code 2), relancer avec la variable.
- [ ] Relancer avec une autre photo : les étapes rejouées en `[atlas]` fonctionnent avec le nouveau fichier.
- [ ] `done` est renvoyé par Atlas quand la page du post apparaît (pas de forçage manuel).

## 6. Hygiène des secrets

- [ ] Lancer un but avec `--secret code=VALEUR_SECRETE_UNIQUE` (par ex. un champ à remplir).
- [ ] Rechercher la valeur dans **toute** la base : le résultat doit être **vide**. `pg_dump` demande les outils client Postgres ; sinon passer par le conteneur :

```bash
pg_dump "postgresql://atlas:atlas@localhost:54329/atlas" | grep -c "VALEUR_SECRETE_UNIQUE"
# sans client local :
docker compose exec -T db pg_dump -U atlas atlas | grep -c "VALEUR_SECRETE_UNIQUE"
# contrôle ciblé : SELECT count(*) FROM runs WHERE variables::text LIKE '%VALEUR_SECRETE_UNIQUE%';
```

  Attendu : `0`. La page web et la sortie du CLI affichent `***`.
- [ ] Vérifier aussi (limite connue) que le secret n'est pas visible sur les captures stockées si le champ n'est pas masqué par l'app.

## 7. Clôture

- [ ] Aucune exécution ne reste `running` sur la page web après les tests.
- [ ] Noter les écarts trouvés et les ouvrir comme tâches.
