# Relais aut_prep sur le téléphone (Note 10+)

Le téléphone traite les commandes à la place de GitHub Actions, qui reste le
secours automatique (voir `cloudflare/gmail-push-worker/README.md`).

```
Mail → Pub/Sub → worker gmailpush ──▶ téléphone (tunnel Cloudflare) : run en quelques secondes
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
curl -fsSL https://raw.githubusercontent.com/eNbMobile/auto_prepa/main/telephone/installer.sh | bash
nano ~/.auto_prepa.env
```

## Tunnel Cloudflare

Le relais écoute seulement sur le téléphone (127.0.0.1:8787) ; le tunnel le
rend joignable par le worker sans rien ouvrir sur la box.

```
cloudflared tunnel login
cloudflared tunnel create auto-prepa
cloudflared tunnel route dns auto-prepa <sous-domaine choisi>
```

Puis `~/.cloudflared/config.yml` :

```
tunnel: auto-prepa
credentials-file: /data/data/com.termux/files/home/.cloudflared/<id du tunnel>.json
ingress:
  - service: http://127.0.0.1:8787
```

## Activation

1. Lancer : `~/.termux/boot/auto_prepa.sh` (ensuite automatique au démarrage).
2. Dans le dépôt GitHub, secrets `TELEPHONE_URL` (adresse du tunnel, en https)
   et `TELEPHONE_TOKEN` (le même que dans `~/.auto_prepa.env`).
3. Actions → **Deployer tableau de bord Cloudflare** → Run workflow.

Pour revenir à GitHub seul : éteindre le relais ; sans battement, le worker
repasse sur GitHub en 3 min au plus.

Journaux : `~/.auto_prepa/relais.log` (service) et `~/.auto_prepa/logs/`
(un fichier par run, gardés sur le téléphone uniquement).
