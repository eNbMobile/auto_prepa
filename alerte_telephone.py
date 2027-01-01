#!/usr/bin/env python3
"""Mail « le téléphone ne répond pas », demandé par le worker gmailpush
(alerte_telephone.yml). Variables : TACHES (noms des tâches ; vide : aucune en
attente, téléphone hors ligne), SUITE (phrase)."""
import os
import sys

from alerte_r2 import _envoyer


def main():
    taches = os.environ.get("TACHES", "")
    if not taches:
        return _envoyer("Téléphone hors ligne",
                        f"Le téléphone ne répond plus.\n\n{os.environ['SUITE']}\n"
                        "Vérifier le courant, la connexion et la batterie.\n")
    return _envoyer(f"Téléphone muet : {taches}",
                    f"Le téléphone ne répond pas.\n\nTâche(s) : {taches}\n{os.environ['SUITE']}\n")


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
