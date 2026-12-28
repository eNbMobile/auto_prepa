#!/usr/bin/env python3
"""Surveillance de la batterie du téléphone (relais_telephone.py).

Le relais lit la batterie toutes les 15 min (Termux:API) et envoie un mail
technique, une seule fois par incident, quand le niveau descend à 40 % ou que
la batterie chauffe (45 °C). Débranché n'est pas un incident : la prise est
programmable et ne charge que pendant les heures creuses.
Lancé comme script, envoie le mail. Variables : SUJET, TEXTE."""
import json
import os
import signal
import subprocess
import sys

DELAI_LECTURE_S = 20
# Seuil d'alerte, et seuil à repasser avant une nouvelle alerte.
NIVEAU_FAIBLE = (40, 50)
CHAUDE = (45.0, 42.0)
LIBELLES = {
    "faible": f"niveau à {NIVEAU_FAIBLE[0]} % ou moins",
    "chaude": "batterie trop chaude",
}
CONSEILS = {
    "faible": "Vérifier la prise programmable, le câble et le chargeur.",
    "chaude": "Éloigner le téléphone de toute source de chaleur et l'aérer.",
}


def lire():
    """{niveau, branche, temperature, surchauffe}, ou None si illisible."""
    try:
        proc = subprocess.Popen(["termux-battery-status"], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                start_new_session=True)
    except OSError:
        return None
    try:
        sortie, _ = proc.communicate(timeout=DELAI_LECTURE_S)
    except subprocess.TimeoutExpired:
        # Sans l'application Termux:API, la commande attend sans fin : arrêter
        # aussi le programme qu'elle a lancé.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.communicate()
        return None
    try:
        brut = json.loads(sortie)
        niveau = brut.get("percentage")
        if niveau is None:
            niveau = round(100 * brut["level"] / brut["scale"])
        niveau, temperature = int(niveau), float(brut["temperature"])
        if not 0 <= niveau <= 100 or not str(brut["plugged"]).strip():
            return None
        return {"niveau": niveau, "branche": brut["plugged"] != "UNPLUGGED",
                "temperature": temperature, "surchauffe": brut.get("health") == "OVERHEAT"}
    except (ValueError, KeyError, TypeError, AttributeError, ZeroDivisionError):
        return None


def decrire(mesure):
    if mesure is None:
        return "illisible"
    return (f"{mesure['niveau']} %, {'branché' if mesure['branche'] else 'débranché'}, "
            f"{mesure['temperature']:.1f} °C")


def motifs(mesure, signales):
    """Incidents en cours. signales : ceux déjà annoncés, qui ne cessent qu'au
    second seuil (pas de mails à répétition autour du premier)."""
    if mesure is None:   # illisible : inchangé
        return set(signales)
    actifs = set()
    if mesure["niveau"] <= NIVEAU_FAIBLE["faible" in signales]:
        actifs.add("faible")
    if mesure["surchauffe"] or mesure["temperature"] >= CHAUDE["chaude" in signales]:
        actifs.add("chaude")
    return actifs


class Suivi:
    """Incidents déjà annoncés, gardés sur disque : un redémarrage du relais ne
    renvoie pas les mêmes mails."""

    def __init__(self, chemin):
        self._chemin = chemin
        try:
            with open(chemin, encoding="utf-8") as f:
                self.signales = set(json.load(f)) & set(LIBELLES)
        except (OSError, ValueError, TypeError):
            self.signales = set()

    def _enregistrer(self):
        try:
            os.makedirs(os.path.dirname(self._chemin), exist_ok=True)
            with open(self._chemin + ".tmp", "w", encoding="utf-8") as f:
                json.dump(sorted(self.signales), f)
            os.replace(self._chemin + ".tmp", self._chemin)
        except OSError:
            pass   # reste en mémoire

    def analyser(self, mesure):
        """(incidents à annoncer, incidents terminés)."""
        actifs = motifs(mesure, self.signales)
        finis = self.signales - actifs
        if finis:
            self.signales -= finis
            self._enregistrer()
        nouveaux = [m for m in LIBELLES if m in actifs - self.signales]
        return nouveaux, [m for m in LIBELLES if m in finis]

    def annonces(self, noms):
        """À appeler une fois le mail parti : sinon, nouvel essai à la lecture suivante."""
        self.signales |= set(noms)
        self._enregistrer()


def message(nouveaux, mesure):
    return (f"Batterie du téléphone : {', '.join(LIBELLES[m] for m in nouveaux)}",
            f"État : {decrire(mesure)}\n\n" + "\n".join(CONSEILS[m] for m in nouveaux) + "\n")


def main():
    from alerte_r2 import _envoyer   # bibliothèques Google : pas dans le relais
    return _envoyer(os.environ["SUJET"], os.environ["TEXTE"])


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
