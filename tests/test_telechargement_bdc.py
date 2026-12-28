#!/usr/bin/env python3
"""Tests du téléchargement en parallèle des bons de commande (controle_stocks.py).

Lancement : python3 -m unittest discover -s tests
"""

import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
from datetime import date
from unittest import mock

import httplib2

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import controle_stocks as cs


class TestEnParallele(unittest.TestCase):
    def test_ordre_conserve(self):
        def lent(n, http):
            time.sleep(0.02 if n % 2 else 0)
            return n * 10
        self.assertEqual(cs._en_parallele(object(), lent, range(30)), [n * 10 for n in range(30)])

    def test_erreur_relancee(self):
        def echoue(n, http):
            if n == 3:
                raise OSError("502")
        with self.assertRaises(OSError):
            cs._en_parallele(object(), echoue, range(20))

    def test_une_connexion_par_fil(self):
        import google_auth_httplib2
        svc = mock.Mock()
        vues = cs._en_parallele(svc, lambda n, http: (threading.get_ident(), http), range(40))
        self.assertTrue(all(isinstance(h, google_auth_httplib2.AuthorizedHttp) for _, h in vues))
        self.assertEqual(len({f for f, _ in vues}), len({(f, id(h)) for f, h in vues}))


class TestTelechargementBdc(unittest.TestCase):
    """Vrai client Drive, réponses HTTP simulées."""

    def _telecharger(self, statut_pdf="200"):
        from googleapiclient.discovery import build
        from googleapiclient.http import HttpMockSequence
        ids = [{"id": f"id{i}", "name": f"BonDeCommande_{i}.pdf"} for i in range(20)]
        ids.append({"id": "double", "name": "BonDeCommande_0.pdf"})
        listes = [{"files": [{"id": "mois"}]}, {"files": [{"id": "jour"}]}, {"files": ids}]
        svc = build("drive", "v3", http=HttpMockSequence(
            [({"status": "200"}, json.dumps(r)) for r in listes]))

        class Connexion:
            def __init__(self, *a, **kw):
                pass

            def request(self, uri, *a, **kw):
                contenu = re.search(r"files/(\w+)", uri).group(1).encode()
                return httplib2.Response({"status": statut_pdf,
                                          "content-length": str(len(contenu))}), contenu
        svc._http.credentials = object()
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(cs, "BDC_DIR", tmp), \
             mock.patch.object(cs, "DRIVE_BDC_FOLDER_ID", "bdc"), \
             mock.patch.object(cs, "_get_drive_service", return_value=svc), \
             mock.patch("google_auth_httplib2.AuthorizedHttp", Connexion):
            dossier = cs.telecharger_bdc_depuis_drive(date(2026, 11, 4))
            if dossier is None:
                return None
            contenus = {}
            for nom in os.listdir(dossier):
                with open(os.path.join(dossier, nom), "rb") as f:
                    contenus[nom] = f.read().decode()
            return contenus

    def test_chaque_bon_a_son_contenu(self):
        self.assertEqual(self._telecharger(),
                         {f"BonDeCommande_{i}.pdf": f"id{i}" for i in range(20)})

    def test_echec_signale(self):
        self.assertIsNone(self._telecharger("404"))


class TestMemoireDesBons(unittest.TestCase):
    """Deux calculs de suite, comme deux tâches du téléphone."""
    G1, G2 = "3000000000001", "3000000000002"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.memoire = os.path.join(self.tmp.name, "memoire")
        self.drive = {}   # nom → contenu du « PDF » (texte de pdftotext)
        self.r1 = {self.G1, self.G2}

    def _bon(self, gencod, qte):
        return f"        {qte}            Produit {gencod[-1]}    dont TVA\n          {gencod}\n"

    def _calculer(self, annulees=()):
        """(ventes, bons téléchargés)"""
        pris = []

        class Requete:
            def __init__(self, reponse):
                self.reponse = reponse

            def execute(self):
                return self.reponse

        class Drive:
            def files(self):
                return self

            def list(_, q, **kw):
                if "mimeType" in q:
                    return Requete({"files": [{"id": "dossier"}]})
                return Requete({"files": [
                    {"id": n, "name": n, "md5Checksum": hashlib.md5(c.encode()).hexdigest()}
                    for n, c in self.drive.items()]})

            def get_media(_, fileId):
                pris.append(fileId)
                return fileId

        class Telechargement:
            def __init__(_, buf, nom):
                buf.write(self.drive[nom].encode())

            def next_chunk(_, **kw):
                return None, True

        def pdftotext(args, **kw):
            with open(args[2], encoding="utf-8") as f:
                return mock.Mock(stdout=f.read(), returncode=0)

        with tempfile.TemporaryDirectory(dir=self.tmp.name) as travail, \
             mock.patch.multiple(cs, BDC_DIR=travail, WORK_DIR=travail, DRIVE_BDC_FOLDER_ID="bdc",
                                 VENTES_BONS_DIR=self.memoire, _VENTES_EN_MEMOIRE={},
                                 _get_drive_service=Drive, charger_gencods_r1=lambda: self.r1,
                                 numeros_annules_registre=lambda: set(annulees)), \
             mock.patch("googleapiclient.http.MediaIoBaseDownload", Telechargement), \
             mock.patch.object(cs.subprocess, "run", pdftotext):
            ventes, libelles = cs.generer_ventes(date(2026, 11, 4))
        self.libelles = libelles
        return ventes, sorted(pris)

    def test_seuls_les_nouveaux_bons_sont_telecharges(self):
        self.drive = {"BonDeCommande_1.pdf": self._bon(self.G1, 2)}
        self.assertEqual(self._calculer(), ({self.G1: 2}, ["BonDeCommande_1.pdf"]))
        libelles = self.libelles
        self.assertEqual(self._calculer(), ({self.G1: 2}, []))
        self.assertEqual(self.libelles, libelles)
        self.drive["BonDeCommande_2.pdf"] = self._bon(self.G1, 3)
        self.assertEqual(self._calculer(), ({self.G1: 5}, ["BonDeCommande_2.pdf"]))

    def test_bon_retire_modifie_ou_annule(self):
        self.drive = {f"BonDeCommande_{i}.pdf": self._bon(self.G1, i) for i in (1, 2, 4)}
        self._calculer()
        self.assertEqual(self._calculer(annulees=["4"]), ({self.G1: 3}, []))
        del self.drive["BonDeCommande_4.pdf"]
        self.drive["BonDeCommande_1.pdf"] = self._bon(self.G2, 7)
        self.assertEqual(self._calculer(), ({self.G1: 2, self.G2: 7}, ["BonDeCommande_1.pdf"]))

    def test_liste_r1_changee_entre_deux_calculs(self):
        self.drive = {"BonDeCommande_1.pdf": self._bon(self.G1, 2) + self._bon(self.G2, 1)}
        self.r1 = {self.G1}
        self.assertEqual(self._calculer()[0], {self.G1: 2})
        self.r1 = {self.G1, self.G2}
        self.assertEqual(self._calculer(), ({self.G1: 2, self.G2: 1}, []))

    def test_memoire_abimee_bon_relu(self):
        self.drive = {"BonDeCommande_1.pdf": self._bon(self.G1, 2)}
        self._calculer()
        for nom in os.listdir(self.memoire):
            with open(os.path.join(self.memoire, nom), "w") as f:
                f.write("{")
        self.assertEqual(self._calculer(), ({self.G1: 2}, ["BonDeCommande_1.pdf"]))

    def test_code_de_lecture_change_bon_relu(self):
        self.drive = {"BonDeCommande_1.pdf": self._bon(self.G1, 2)}
        self._calculer()
        with mock.patch.object(cs, "_RE_QTY", re.compile(cs._RE_QTY.pattern + "(?:)")):
            self.assertEqual(self._calculer(), ({self.G1: 2}, ["BonDeCommande_1.pdf"]))

    def test_vieux_bons_purges(self):
        os.makedirs(self.memoire)
        vieux = os.path.join(self.memoire, "vieux.json")
        open(vieux, "w").close()
        os.utime(vieux, (0, 0))
        self.drive = {"BonDeCommande_1.pdf": self._bon(self.G1, 2)}
        self._calculer()
        self.assertEqual(len(os.listdir(self.memoire)), 1)
        self.assertFalse(os.path.exists(vieux))

    def test_sans_memoire_sur_github(self):
        self.memoire = ""
        self.drive = {"BonDeCommande_1.pdf": self._bon(self.G1, 2)}
        self._calculer()
        self.assertEqual(self._calculer(), ({self.G1: 2}, ["BonDeCommande_1.pdf"]))


if __name__ == "__main__":
    unittest.main()
