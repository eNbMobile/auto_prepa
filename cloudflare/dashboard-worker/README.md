# Worker "wf" — tableau de bord

Page web unique (Cloudflare Worker) qui regroupe le lancement de plusieurs
workflows GitHub Actions, au lieu d'avoir un worker et une URL par workflow
(`ctrl` pour le contrôle des stocks, `anticip` pour l'anticipation).

Les workflows disponibles sur la page :

| Carte | Workflow | Choix proposés |
| --- | --- | --- |
| **Contrôle Stocks** | téléphone (`relais_telephone.py`), `controle_stocks.yml` en secours | jours cumulés (1 à 7) + dernier jour de ventes (automatique, aujourd'hui, hier, avant-hier, ou date saisie) |
| **Anticipation Commandes** | `anticipation_commandes.yml` | commandes du jour, de demain, ou date saisie |
| **Générer Ventes** | `generer_ventes.yml` | aujourd'hui, hier, avant-hier, ou date saisie |
| **Calculer Stocks Insuffisants** | téléphone (`relais_telephone.py`), `calculer_stocks_insuffisants.yml` en secours | jours de ventes : par défaut **aujourd'hui + toutes les commandes futures (jusqu'à J+7, le client ne peut pas commander au-delà)**, ou dates saisies (`JJ/MM/AAAA`, plusieurs séparées par un espace) + nom du fichier J1 (défaut `j1.xlsx`) + seuil (défaut **2**, ou 3, 4, 5) : stock du jour moins les ventes de ces jours, envoie le PDF des stocks insuffisants (stock du matin, ventes prévisionnelles, stock restant) par mail aux deux adresses du contrôle de stocks, puis dépose le fichier J1 dans MobUDrive_Bons sous le nom `stock.xlsx` (l'ancien part à la corbeille) |
| **Déplacer commandes** | téléphone (`relais_telephone.py`), `deplacer_commandes.yml` en secours | n° de commande(s) + jour cible : lendemain de la commande, aujourd'hui, demain, après-demain, ou date saisie (`JJ/MM/AAAA` ou `JJ/MM`) ; case **Forcer** pour déplacer tout de suite au lieu d'attendre le run du soir (étape « Déplacer commandes en attente » de `routine_soir.yml`) ; case **Supprimer** pour supprimer la commande (corbeille Drive) au lieu de la déplacer — seule : ce soir, avec **Forcer** : tout de suite |
| **Manquants** | téléphone (`relais_telephone.py`), `manquants.yml` en secours | aucun choix : PDF, une feuille par personne (répartition lue dans la feuille Google Sheets « Manquants - répartition par prénom »), des ruptures et substitutions du fichier `substitutions_shortages_list_AAAAMMJJ` déposé dans Drive GITHUB/Manquants (déposé dans le même dossier), quantités et CA par préparateur et fichier traité tel quel dans MobUDrive_Config/Archives/manquants/MM_AAAA/ (`manquants_preparateurs_JJ_MM.csv`, `manquants_JJ_MM.csv`) |
| **Visuels manquants** | aucun (worker et bucket R2 `visuels`) | 10 produits sans visuel à la fois, les plus commandés d'abord : lien Courses U, adresse de la photo collée (reprise en 400 px), image collée ou choisie, aperçu puis validation. Convertie en PNG de 400 px dans le navigateur, elle est écrite dans le bucket sans jamais remplacer un visuel existant. « Introuvable » : le produit n'est plus proposé. Liste calculée chaque soir par `collecte_ean.py` |
| **Relais GitHub** | aucun (Durable Object du worker `gmailpush`) | suspendre sans limite, pendant une durée ou jusqu'à une heure (Paris) ; réactiver. Actif : téléphone muet, GitHub prend le relais après l'attente prévue pour la tâche (README de `gmail-push-worker`). Suspendu : GitHub ne lance plus rien à sa place, y compris depuis `wf2` ; toutes les demandes attendent le retour du téléphone, et les délais repartent de zéro à la fin de la suspension. Un échec signalé par le téléphone est toujours repassé à GitHub |
| **Batterie du téléphone** | aucun (Durable Object du worker `gmailpush`) | courbe du niveau sur 24 h, 48 h ou 7 jours, périodes de charge en fond. Un relevé toutes les 15 min, envoyé par le téléphone avec son battement (gardé puis envoyé au retour du réseau) |

Une variante **`wf2`** (dossier `cloudflare/dashboard2-worker`) reprend exactement
cette page, sans les cartes « Générer Ventes », « Visuels manquants », « Relais GitHub » et « Batterie du téléphone » : voir son README.

Chaque carte se lance indépendamment, sans recharger la page : le résultat
(succès ou erreur) s'affiche sous le bouton, avec un lien vers le run
correspondant dans GitHub Actions.

Les dates sont calculées sur le fuseau **Europe/Paris**, quel que soit le
fuseau du navigateur ou du serveur, et validées côté worker (format
`JJ/MM/AAAA` + date réellement existante).

Pour le contrôle des stocks, l'option « Automatique » n'envoie aucune date :
c'est le workflow qui garde alors sa logique habituelle (hier, ou samedi
quand on est lundi).

## Déploiement

### Automatique (GitHub Actions)

Le workflow `.github/workflows/deploy_tableau_de_bord.yml` déploie `wf` et
`wf2` à chaque push sur `main` qui touche `cloudflare/dashboard-worker/` ou
`cloudflare/dashboard2-worker/` (et à la demande, onglet Actions). Secrets du
dépôt à créer une fois (Settings → Secrets and variables → Actions) :

- `CLOUDFLARE_API_TOKEN` : token Cloudflare créé avec le modèle
  « Edit Cloudflare Workers » (dash.cloudflare.com → My Profile → API Tokens) ;
- `CLOUDFLARE_ACCOUNT_ID` : identifiant du compte (colonne de droite de la page
  Workers & Pages) ;
- `WF_GH_TOKEN` (facultatif) : s'il est défini, il est installé comme secret
  `GH_TOKEN` des deux workers à chaque déploiement. Indispensable au premier
  déploiement de `wf2`, sauf à le définir à la main (`wrangler secret put`).

### À la main

Prérequis : Node.js et `npx` disponibles en local.

```bash
cd cloudflare/dashboard-worker
npx wrangler login          # une seule fois, ouvre le navigateur pour s'authentifier
npx wrangler secret put GH_TOKEN   # même token que pour les workers "ctrl" et "anticip"
npx wrangler deploy
```

Le nom du worker (`wf` dans `wrangler.toml`) détermine l'URL obtenue :
`https://wf.coopu.workers.dev` (même sous-domaine de compte que
`ctrl` et `anticip` si tu déploies sur le même compte Cloudflare).

Les workers `ctrl` et `anticip` continuent de fonctionner : ce tableau de bord
s'ajoute à eux, il ne les remplace pas et ne les supprime pas. Une fois le
tableau de bord en place, tu peux les laisser en l'état ou les supprimer via
le dashboard Cloudflare.

## Secret `GH_TOKEN`

Token GitHub avec le droit de déclencher les workflows :

- **Token classique** : scope `repo` (ou `public_repo` si dépôt public) + `workflow`.
- **Token fine-grained** : accès au dépôt `eNbMobile/auto_prepa` avec la permission
  `Actions: Read and write`.

C'est exactement le même token que celui déjà utilisé par `ctrl` et `anticip`.

## Ajouter un workflow à la page

1. Ajouter une entrée dans l'objet `WORKFLOWS` de `src/index.js` (fichier du
   workflow, libellé, et fonction `buildInputs` qui valide les champs du
   formulaire et renvoie les `inputs` envoyés à GitHub).
2. Ajouter la carte `<section class="card">` correspondante dans la constante
   `PAGE`, précédée de `<!--carte:<clé>-->` et avec `data-workflow="<clé>"` sur
   le `<form>`. Elle apparaît alors aussi sur `wf2`.
3. Pour masquer une carte sur un déploiement, ajouter sa clé à la variable
   `MASQUER` de son `wrangler.toml` (ex. `MASQUER = "generer_ventes"` pour `wf2`).

Le JavaScript de la page est générique : tout `<select data-date-toggle>`
affiche automatiquement le champ date quand l'option `date` est choisie, et
tout `<form data-workflow>` est envoyé en JSON sur `/dispatch`.

## Test rapide

Une fois déployé, ouvrir l'URL du worker, régler les menus déroulants d'une
carte puis cliquer sur son bouton. Le statut s'affiche sous le bouton et le run
apparaît dans GitHub → Actions.

Attention : comme pour `ctrl` et `anticip`, la page n'est pas protégée par mot
de passe — toute personne connaissant l'URL peut lancer les workflows.
