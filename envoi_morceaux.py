"""Envoi d'un gros fichier à Google (Drive, Gmail) par morceaux.

D'un bloc, il dépasse le délai de 60 s sur une connexion lente (téléphone).
En cas de coupure, on demande à Google ce qu'il a déjà reçu et on continue à
partir de là : rien n'est envoyé deux fois, même si c'est la réponse finale qui
s'est perdue. Le num_retries de la bibliothèque ne le fait pas (il renvoie un
morceau déjà lu, donc vide)."""
import time

import httplib2
from googleapiclient.errors import HttpError

TAILLE_MORCEAU = 1024 * 1024
REPRISES = 4          # coupures de suite tolérées
PAUSE_S = 3


def envoyer(requete):
    """Exécute une requête Google dont le media_body est « resumable »."""
    reprises, reponse, avancement = 0, None, -1
    while reponse is None:
        try:
            _, reponse = requete.next_chunk()
        except (OSError, httplib2.HttpLib2Error, HttpError) as e:
            if isinstance(e, HttpError) and int(e.resp.status) not in (429, 500, 502, 503, 504):
                raise
            if requete.resumable_progress > avancement:
                avancement, reprises = requete.resumable_progress, 0
            reprises += 1
            if reprises > REPRISES:
                raise
            time.sleep(PAUSE_S * reprises)
    return reponse
