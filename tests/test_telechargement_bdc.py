#!/usr/bin/env python3
"""Tests du téléchargement en parallèle des bons de commande (controle_stocks.py).

Lancement : python3 -m unittest discover -s tests
"""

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


if __name__ == "__main__":
    unittest.main()
