# Relais aut_prep sur le téléphone (Note 10+)

Le téléphone traite les commandes à la place de GitHub Actions, qui reste le
secours automatique (voir `cloudflare/gmail-push-worker/README.md`).

```
Mail → Pub/Sub → worker gmailpush ──▶ téléphone (tunnel privé Cloudflare) : run en quelques secondes
                                  └─▶ GitHub Actions si le téléphone ne répond pas
```

## Réglages du téléphone (une fois)

- Paramètres → Batterie → **Protéger la batterie** (charge limitée à 85 %).
- Paramètres → Applications → Termux → Batterie → **Non restreinte**.
- Installer depuis **F-Droid** (pas le Play Store) : Termux, Termux:Boot, Termux:API.
  Ouvrir Termux:Boot une fois pour l'activer.

## Installation

Dans Termux :

```
curl -fsSLO https://raw.githubusercontent.com/eNbMobile/auto_prepa/main/telephone/installer.sh && bash installer.sh
nano ~/.auto_prepa.env
```

## Tunnel privé (Workers VPC, sans domaine)

Le relais écoute seulement sur le téléphone (127.0.0.1:8787). Le worker le
joint par un tunnel Cloudflare privé (Workers VPC, gratuit pendant la bêta) :
rien d'exposé sur Internet, pas de domaine, rien à ouvrir sur la box.

Dans le tableau de bord Cloudflare :

1. **Zero Trust → Réseaux → Tunnels → Créer un tunnel** (type Cloudflared),
   nom `auto-prepa`. Copier le **jeton** affiché dans la commande
   d'installation (la longue chaîne après `--token`) → `TUNNEL_TOKEN` dans
   `~/.auto_prepa.env`. Ne pas ajouter de nom d'hôte public.
2. **Workers & Pages → VPC → VPC Services → Create** : nom `telephone`,
   tunnel `auto-prepa`, hôte `127.0.0.1`, port HTTP `8787`. Noter le
   **Service ID**.
3. Le jeton d'API `CLOUDFLARE_API_TOKEN` du dépôt doit avoir la permission
   **Connectivity Directory : Bind** (sinon le déploiement échoue).

## Activation

1. Lancer : `~/.termux/boot/auto_prepa.sh` (ensuite automatique au démarrage).
2. Dans le dépôt GitHub, secrets `TELEPHONE_VPC_ID` (le Service ID) et
   `TELEPHONE_TOKEN` (le même que dans `~/.auto_prepa.env`).
3. Actions → **Deployer tableau de bord Cloudflare** → Run workflow.

Pour revenir à GitHub seul : éteindre le relais ; sans battement, le worker
repasse sur GitHub en 3 min au plus.

L'assemblage et le retrait d'anticipation déclenchés par un run du téléphone
tournent aussi sur le téléphone (file `~/.auto_prepa/anticipation/`) ; en cas
d'échec, ils sont repassés aux workflows GitHub correspondants.

La carte **Déplacer commandes** du tableau de bord (`wf` / `wf2`) s'exécute
aussi sur le téléphone (file `~/.auto_prepa/deplacements/`) ; s'il ne répond
pas, ou pour les commandes en erreur, `deplacer_commandes.yml` prend le relais
sur GitHub. Le déplacement effectif du soir reste dans `routine_soir.yml`.

La carte **Contrôle Stocks** s'exécute aussi sur le téléphone (file
`~/.auto_prepa/controles/`), dans un dossier neuf : stocks, bons de commande,
ventes et config sont repris de Drive à chaque fois. Si le téléphone ne répond
pas, si le contrôle échoue, si le mail ne part pas ou si le relais est coupé
avant son envoi, `controle_stocks.yml` prend le relais sur GitHub.

Après une modification de `relais_telephone.py`, le relais se redémarre tout
seul (`redemarrage_relais.py`) : dès que le nouveau code est récupéré (après une
commande, ou toutes les 20 min environ) et après 45 s sans activité. À la main :
`git -C ~/auto_prepa pull --ff-only && ~/.termux/boot/auto_prepa.sh`.

À la fin de chaque commande, les visuels absents du bucket R2 « visuels » sont
cherchés sur Courses U et ajoutés par le worker `gmailpush`
(`visuels_coursesu.py`, téléphone uniquement, en tâche de fond). Si le site
refuse l'accès, nouvel essai 6 h plus tard au plus tôt. Journal :
`~/.auto_prepa/visuels/visuels.log`.

Journaux : `~/.auto_prepa/relais.log` (service) et `~/.auto_prepa/logs/`
(un fichier par run, `-anticipation` pour l'anticipation, `-deplacement` pour les déplacements,
`-controle` pour les contrôles de stock, gardés sur le
téléphone uniquement).
