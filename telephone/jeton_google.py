#!/usr/bin/env python3
"""Crée le jeton Google du téléphone (GOOGLE_TOKEN_JSON) et l'écrit dans
~/.auto_prepa.env, sans l'afficher.

Utilise le client OAuth du projet Google Cloud d'auto_prepa (identifiant et
code secret, demandés au lancement). Le navigateur du téléphone s'ouvre sur la
page d'autorisation Google ; après validation, Google revient sur ce script
(localhost), qui enregistre le jeton. Le jeton de GitHub (secret
GOOGLE_TOKEN_JSON) reste valable : les deux coexistent.

    python ~/auto_prepa/telephone/jeton_google.py
"""
import getpass
import os
import re

from google_auth_oauthlib.flow import InstalledAppFlow

# Mêmes autorisations que auto_prepa.py (Sheets passe par le scope drive).
SCOPES = [
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/gmail.modify",
]
FICHIER_ENV = os.path.expanduser("~/.auto_prepa.env")


def main():
    client_id = input("Identifiant client OAuth (…apps.googleusercontent.com) : ").strip()
    client_secret = getpass.getpass("Code secret du client (rien ne s'affiche, c'est normal) : ").strip()
    flow = InstalledAppFlow.from_client_config({"installed": {
        "client_id": client_id,
        "client_secret": client_secret,
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "redirect_uris": ["http://localhost"],
    }}, SCOPES)
    # Ouvre la page Google dans le navigateur du téléphone.
    os.environ.setdefault("BROWSER", "termux-open-url")
    creds = flow.run_local_server(
        port=8085, open_browser=True,
        authorization_prompt_message="Si le navigateur ne s'ouvre pas, ouvre ce lien : {url}",
        success_message="Jeton créé : tu peux revenir dans Termux.",
        access_type="offline", prompt="consent",
    )
    if not creds.refresh_token:
        raise SystemExit("Google n'a pas renvoyé de jeton durable : relance le script.")

    ligne = "GOOGLE_TOKEN_JSON='" + creds.to_json().replace("\n", "") + "'"
    contenu = open(FICHIER_ENV).read() if os.path.exists(FICHIER_ENV) else ""
    if re.search(r"^GOOGLE_TOKEN_JSON=.*$", contenu, flags=re.M):
        contenu = re.sub(r"^GOOGLE_TOKEN_JSON=.*$", lambda _: ligne, contenu, flags=re.M)
    else:
        contenu += ("" if contenu.endswith("\n") or not contenu else "\n") + ligne + "\n"
    with open(FICHIER_ENV, "w") as f:
        f.write(contenu)
    os.chmod(FICHIER_ENV, 0o600)
    print("GOOGLE_TOKEN_JSON enregistré dans ~/.auto_prepa.env.")


if __name__ == "__main__":
    main()
