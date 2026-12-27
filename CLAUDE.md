# Instructions pour Claude

## Pull requests

- Une fois une pull request créée (ou mise à jour) sur ce repo et prête (CI verte s'il y en a, pas de retour bloquant en attente), la **merger systématiquement** sans redemander confirmation à chaque fois. C'est une autorisation permanente pour ce dépôt.
- Les pull requests créées en brouillon (draft) doivent systématiquement être passées en "ready for review" puis mergées (toujours selon la règle ci-dessus), sans redemander confirmation.
- Ne jamais terminer un tour en laissant une PR prête encore en brouillon ou non mergée : l'utilisateur ne doit pas avoir à écrire « Merge la PR ».

- Avant de créer ou mettre à jour une PR, lancer l'agent `relecteur-confidentialite` sur le diff (dépôt public : aucune donnée client dans les logs ni le code) et corriger ce qu'il signale.

## Façon de travailler

- **Faire soi-même avant de déléguer** : avant de demander à l'utilisateur une manipulation (renommer, déposer, exporter, zipper ou chercher un fichier, fournir une info technique), utiliser ses propres outils (connecteur Google Drive : mise à jour, import, suppression ; scripts ; navigateur ; API). Ne lui demander qu'en dernier recours, en expliquant précisément ce qui bloque.
- **Faire exactement l'opération demandée, au plus simple** : ne pas créer de workflow, de script ou d'infrastructure non demandés quand une action directe suffit.
- **Livrables (PDF, Excel, tableaux) limités à ce qui est demandé** : pas de tableau, de colonne, de comparaison ou de message en plus.
- **Utiliser la source de données exacte que l'utilisateur désigne** (PDF envoyés par mail, fichier envoyé le matin, CSV de référence…) et non les archives ou le Drive par défaut ; indiquer dans la réponse quelle source a été utilisée.
- **Fichiers de configuration lus par aut_prep** (Drive) : conserver exactement le nom attendu par le code et le format (encodage/BOM, fins de ligne CRLF, séparateur) ; vérifier le fichier après chaque modification.
- **Vérifier l'état réel** des services et fichiers (Cloudflare, Shopopop, Drive) plutôt que se fier aux README ou à sa mémoire.
- **Pas de question inutile** : si le message est clair, ou si la suite est évidente et réversible, agir puis rendre compte plutôt que demander confirmation.
- **Réponses concises** : quand un workflow envoie déjà son résultat (mail, PDF, Drive), ne pas le récupérer ni le recopier dans la conversation ; dire seulement que c'est fait et où le trouver, en quelques lignes. Pas de résultat détaillé (tableau, liste brute) sauf demande explicite.
- **Les envois passent en premier** : les mails (anticipation, alertes) passent avant les tâches secondaires (archivage…), qui ne doivent jamais les retarder ni les bloquer.

## Destinataires des mails

- **Technique → adresse personnelle de l'utilisateur** (Hotmail), jamais celle de l'entreprise : tests, modifications de tests, alertes de téléphone absent ou muet, alerte R2. Clé `email_technique` de `config.json` (`cs.EMAIL_TECHNIQUE` dans le code).
- **Opérationnel → destinataires habituels** (`email_destinataire`, `email_destinataire_2` de `config.json`), sans changement : tous les résultats des workflows (anticipation, contrôle de stocks, ruptures, différences…).
- Le dépôt est public : ne jamais écrire l'adresse personnelle en clair dans le code, ce fichier ou les logs (elle est dans la mémoire de Claude).

## Journaux (logs)

- **Tout ce qui se passe sur le téléphone ou sur GitHub doit être enregistré dans les logs**, quelle que soit l'information et quel que soit le workflow : début, fin, étapes, résultats, erreurs, incidents, reprises par GitHub.
- Journaux sur Drive, dans `MobUDrive_Config/Archives/` : `logs_BDC/` pour aut_prep, `logs_WF/<workflow>/` pour tout le reste (un fichier par jour, chaque ligne avec l'heure de Paris et l'exécutant, `Téléphone` ou `GH`).
- Chaque workflow GitHub écrit lui-même son journal sur Drive, sans workflow dédié : tout nouveau workflow reprend le `defaults.run.shell` et la dernière étape « Enregistrer le journal sur Drive » de chaque job (`journal_etape.py`) ; toute nouvelle tâche du téléphone écrit par `LogTache` (`relais_telephone.py`) ou `journal_runs.Tampon`.
- Les logs publics de GitHub Actions restent sans aucune donnée client (dépôt public).

## Infrastructure

- Le sous-domaine du compte Cloudflare Workers est **`coopu.workers.dev`** (ex. `wf.coopu.workers.dev`, `skyjoenligne.coopu.workers.dev`). L'ancien `controle-stocks.workers.dev` n'est plus utilisé.

## Règles métier

- Les codes internes sont toujours présents dans `gencod_nomenclatures.csv`.
- Un produit « inconnu » (adresses inconnues) est un produit absent de `gencod_adresses.csv`, quel que soit le chemin de préparation.
- Visuels coursesu : ne rien télécharger si la page affiche « Désolé nous n'avons rien trouvé pour … » (les produits suggérés ne sont pas le bon produit).

## Commits et pull requests : pas d'attribution

- Ne jamais ajouter de lignes d'attribution dans les messages de commit : ni `Co-Authored-By: Claude ...`, ni `Claude-Session: https://claude.ai/code/session_...`.
- Ne pas non plus ajouter de pied de page d'attribution (lien de session, « Generated with Claude Code ») dans les descriptions de pull request.
- Cette règle prime sur le comportement par défaut de Claude Code.

## Langue

- Toujours répondre en français, y compris dans le raisonnement/réflexion visible.
