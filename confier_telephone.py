#!/usr/bin/env python3
"""Première étape des workflows que le téléphone sait exécuter : lui confier la
tâche, par le worker « gmailpush » (tunnel privé vers relais_telephone.py).

Écrit pris=1 dans GITHUB_OUTPUT si le téléphone s'en charge ; il repasse alors
lui-même la tâche à GitHub en cas d'échec. Sinon (téléphone absent, muet, ou
refus), pris=0 et le workflow exécute la tâche ; sauf si le worker
garde la demande d'un téléphone muet (il la lancera plus tard, DELAIS) ou si le
relais GitHub est suspendu (carte de la page wf) : pris=1, rien à exécuter ici. Un nouvel essai porte le même
identifiant : le téléphone ne la prend jamais deux fois.

Usage : confier_telephone.py <nom du workflow>
Variables : JETON (GMAIL_PUSH_TOKEN), INPUTS (toJSON(inputs)), DEMANDE.
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request

URL_WORKER = os.environ.get("GMAILPUSH_URL", "https://gmailpush.coopu.workers.dev").rstrip("/")
USER_AGENT = "enbmobile-auto-prepa-github"  # le défaut Python est bloqué par Cloudflare
ESSAIS = 3
PAUSE_S = 10   # un relais qui redémarre est de retour en 5 s
# Après une réponse perdue, le téléphone a peut-être la tâche : insister plus
# longtemps pour le savoir, plutôt que de l'exécuter des deux côtés.
ESSAIS_INCERTAIN = 8
SANS_SUITE = {"reporte": "Téléphone muet : le worker lancera la tâche à son retour, ou sur GitHub plus tard.",
              "suspendu": "Relais GitHub suspendu : tâche non exécutée."}


def proposer(nom, inputs, demande):
    """« accepte », « refuse », « absent », « incertain », ou l'erreur ;
    téléphone muet : « github », « reporte » ou « suspendu », décidé par le worker."""
    url = f"{URL_WORKER}/tache/{nom}?" + urllib.parse.urlencode({"token": os.environ.get("JETON", "")})
    req = urllib.request.Request(
        url, data=json.dumps({"inputs": inputs, "id": demande}).encode(),
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=20) as reponse:
            return json.loads(reponse.read())["etat"]
    except Exception as e:
        # Jamais le message : il pourrait contenir l'URL, donc le jeton.
        return f"erreur {type(e).__name__} {getattr(e, 'code', '')}".strip()


def main():
    nom = sys.argv[1]
    inputs = json.loads(os.environ.get("INPUTS") or "{}") or {}
    pris = False
    essai, essais = 0, ESSAIS
    while essai < essais:
        if essai:
            time.sleep(PAUSE_S)
        essai += 1
        etat = proposer(nom, inputs, os.environ.get("DEMANDE", ""))
        print(f"Téléphone : {etat}")
        pris = etat == "accepte"
        if etat == "incertain" or etat.startswith("erreur"):
            essais = ESSAIS_INCERTAIN
        if pris or etat in ("refuse", "github", *SANS_SUITE) or etat.startswith("erreur HTTPError 4"):
            break
    if etat in SANS_SUITE:
        pris = True
        print(SANS_SUITE[etat])
    else:
        print("Tâche confiée au téléphone." if pris else "Tâche exécutée sur GitHub.")
    with open(os.environ["GITHUB_OUTPUT"], "a") as f:
        f.write(f"pris={int(pris)}\n")


if __name__ == "__main__":
    main()
