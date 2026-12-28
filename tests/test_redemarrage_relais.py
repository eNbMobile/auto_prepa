"""Redémarrage automatique du relais : vrai relais, dans la vraie boucle de
telephone/lancer.sh, avec un faux aut_prep préchauffé."""
import os
import shutil
import signal
import socket
import subprocess
import sys
import time

import pytest

ICI = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAUX_AUT_PREP = """
import sys
import redemarrage_relais as rr
rr.CALME_S, rr.INTERVALLE_S = 1.5, 0.2
print("[jalon] prechargement pret", flush=True)
depart = rr.surveiller()
sys.stdin.readline()
depart.set()
"""


class Relais:
    def __init__(self, dossier, ancien):
        self.code = dossier / "auto_prepa"
        self.code.mkdir()
        for nom in ("relais_telephone.py", "redemarrage_relais.py", "journal_runs.py", "jours_fermes.py",
                    "alerte_batterie.py"):
            shutil.copy(os.path.join(ICI, nom), self.code)
        (self.code / "auto_prepa.py").write_text(FAUX_AUT_PREP)
        self.fichier = self.code / "relais_telephone.py"
        if ancien:   # relais d'avant cette fonction : pas d'empreinte transmise
            texte = self.fichier.read_text()
            assert '        "RELAIS_EMPREINTE": EMPREINTE,\n' in texte
            self.fichier.write_text(texte.replace('        "RELAIS_EMPREINTE": EMPREINTE,\n', ""))
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        env = {**os.environ, "HOME": str(dossier), "RELAIS_PORT": str(port), "RELAIS_PRECHAUFFE": "1",
               "GMAILPUSH_URL": "http://127.0.0.1:9",
               **{v: "x" for v in ("GOOGLE_TOKEN_JSON", "DRIVE_CONFIG_FOLDER_ID", "GH_PAT",
                                   "GMAIL_PUSH_TOKEN", "TELEPHONE_TOKEN")}}
        env.pop("RELAIS_EMPREINTE", None)
        self.journal = dossier / "relais.log"
        self.proc = subprocess.Popen(
            ["bash", "-c", f"while true; do {sys.executable} {self.fichier}; sleep 0.5; done"],
            env=env, stdout=open(self.journal, "w"), stderr=subprocess.STDOUT, start_new_session=True)

    def demarrages(self):
        return self.journal.read_text().count("relais prêt")

    def attendre(self, n, delai=20):
        fin = time.time() + delai
        while self.demarrages() < n and time.time() < fin:
            time.sleep(0.1)
        return self.demarrages()

    def modifier(self, ajout="\n# nouvelle version\n"):
        with open(self.fichier, "a") as f:
            f.write(ajout)


@pytest.fixture
def relais(tmp_path):
    lances = []

    def lancer(ancien=False):
        lances.append(Relais(tmp_path, ancien))
        assert lances[-1].attendre(1) == 1
        return lances[-1]

    yield lancer
    for r in lances:
        os.killpg(r.proc.pid, signal.SIGKILL)
        r.proc.wait()


def test_redemarre_une_seule_fois_quand_le_code_change(relais):
    r = relais()
    time.sleep(3)
    assert r.demarrages() == 1        # code inchangé : rien
    r.modifier()
    assert r.attendre(2) == 2
    time.sleep(4)
    assert r.demarrages() == 2        # nouvelle version en service : pas de boucle


def test_relais_anterieur_redemarre(relais):
    r = relais(ancien=True)
    shutil.copy(os.path.join(ICI, "relais_telephone.py"), r.fichier)   # git pull
    assert r.attendre(2) == 2
    time.sleep(4)
    assert r.demarrages() == 2


def test_pas_de_redemarrage_si_nouveau_code_casse(relais):
    r = relais()
    r.modifier("\nerreur de syntaxe(\n")
    time.sleep(5)
    assert r.demarrages() == 1


def test_attend_la_fin_des_demandes_en_file(relais, tmp_path):
    r = relais()
    file = tmp_path / ".auto_prepa" / "controles"
    file.mkdir(parents=True, exist_ok=True)
    demande = file / "1.json.en_cours"
    demande.write_text("{}")
    r.modifier()
    time.sleep(4)
    assert r.demarrages() == 1
    demande.unlink()
    assert r.attendre(2) == 2
