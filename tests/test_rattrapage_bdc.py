#!/usr/bin/env python3
"""
Rattrapage le soir des BonDeCommande dont l'archivage Drive par aut_prep a
echoue (03/11/2026, cde 57069955 : 502 de Drive, commande absente des ventes
du 04/11). Le PDF est repris depuis l'email de confirmation, sauf s'il existe
deja ailleurs dans Drive (deplace vers un autre jour, ou mis a la corbeille).

Lancement : python3 -m unittest discover -s tests
"""

import base64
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


class _Req:
    def __init__(self, valeur):
        self.valeur = valeur

    def execute(self, **kw):
        return self.valeur


SUJETS = {
    "m1": "Confirmation commande 04/11/2026 à 10:30 -- Mme A - N° cde:57069955",  # manquant
    "m2": "Confirmation commande 04/11/2026 à 11:00 -- Mme B - N° cde:57000001",  # deja la
    "m3": "Confirmation commande 04/11/2026 à 12:00 -- Mme C - N° cde:57000002",  # deplace
    "m4": "Confirmation commande 05/11/2026 à 12:00 -- Mme D - N° cde:57000003",  # autre jour
    "m5": "Confirmation commande 04/11/2026 à 13:00 -- Mme E - N° cde:57000004",  # annulee
}


class _Gmail:
    def users(self):
        return self

    def messages(self):
        return self

    def attachments(self):
        return self

    def list(self, **kw):
        return _Req({"messages": [{"id": i} for i in SUJETS]})

    def get(self, userId, id, format=None, metadataHeaders=None, messageId=None):
        if messageId:  # piece jointe
            return _Req({"data": base64.urlsafe_b64encode(b"%PDF").decode()})
        return _Req({"payload": {
            "headers": [{"name": "Subject", "value": SUJETS[id]}],
            "parts": [{"filename": "bon_encaissement.pdf", "body": {"attachmentId": "a1"}}],
        }})


class _Drive:
    def __init__(self):
        self.crees = []

    def files(self):
        return self

    def list(self, q, **kw):
        if "in parents" in q:  # contenu du dossier du jour
            return _Req({"files": [{"name": "BonDeCommande_57000001.pdf"}]})
        if "57000002" in q:  # existe dans un autre dossier
            return _Req({"files": [{"id": "x"}]})
        return _Req({"files": []})

    def create(self, body, media_body, fields):
        self.crees.append(body["name"])
        return _Req({"id": "nouveau"})


class TestRattrapageBdc(unittest.TestCase):
    def setUp(self):
        self.drive = _Drive()
        self._sauve = {n: getattr(cs, n) for n in (
            "DRIVE_BDC_FOLDER_ID", "_charger_gmail_filters", "_get_gmail_service",
            "_get_drive_service", "_get_or_create_subfolder_drive",
            "numeros_annules_registre")}
        cs.DRIVE_BDC_FOLDER_ID = "bdc"
        cs.numeros_annules_registre = lambda: {"57000004"}
        cs._charger_gmail_filters = lambda: {"conf_from": "no-reply@exemple.fr"}
        cs._get_gmail_service = lambda: _Gmail()
        cs._get_drive_service = lambda: self.drive
        cs._get_or_create_subfolder_drive = lambda svc, parent, nom: f"{parent}/{nom}"

    def tearDown(self):
        for nom, valeur in self._sauve.items():
            setattr(cs, nom, valeur)

    def test_seul_le_bdc_jamais_archive_est_rattrape(self):
        rattrapes = cs.rattraper_bdc_manquants_gmail(date(2026, 11, 4))
        self.assertEqual(rattrapes, ["57069955"])
        self.assertEqual(self.drive.crees, ["BonDeCommande_57069955.pdf"])

    def test_sans_dossier_bdc_configure_rien_n_est_fait(self):
        cs.DRIVE_BDC_FOLDER_ID = ""
        self.assertEqual(cs.rattraper_bdc_manquants_gmail(date(2026, 11, 4)), [])
        self.assertEqual(self.drive.crees, [])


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
