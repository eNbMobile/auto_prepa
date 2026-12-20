#!/usr/bin/env python3
"""
Tests de _commande_deja_traitee : une commande regeneree (email de
confirmation remis a traiter) est reconnue comme deja preparee.

Lancement : python3 -m unittest discover -s tests
"""

import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import auto_prepa as ap

BDC_ID = "id_bdc"
BONS_ID = "id_bons"
MANUEL_ID = "id_manuel"

TEXTE_BON = """\
Commande : 54868421 - H9 99008447250800 LIVRAISON PAIEMENT EN LIGNE

Mme DUPONT MARIE                    BON D'ENCAISSEMENT

                                   SAMEDI 12/09/2026      13h00 - 14h00

Total de la commande 37 articles 78 produits
"""

DOSSIER_MANUEL = {"id": MANUEL_ID, "name": "traitement manuel", "parents": [BDC_ID],
                  "mimeType": "application/vnd.google-apps.folder"}

# Propriete Drive posee sur le BonDeCommande archive : trace qu'une commande
# a ete preparee (bon de preparation genere).
PREPAREE = {"appProperties": {ap.BON_GENERE_PROP: "1"}}


class _FakeRequete:
    def __init__(self, resultat=None, effet=None):
        self._resultat = resultat if resultat is not None else {}
        self._effet = effet

    def execute(self):
        if self._effet is not None:
            self._effet()
        return self._resultat


class _FakeExport:
    """Imite MediaIoBaseDownload sur un export CSV : ecrit le contenu d'un coup."""

    def __init__(self, contenu):
        self.contenu = contenu


class _FakeDownloader:
    def __init__(self, buf, requete):
        self._buf = buf
        self._requete = requete

    def next_chunk(self):
        self._buf.write(self._requete.contenu.encode("utf-8"))
        return None, True


class _FakeFiles:
    """Mini moteur Drive : filtre le store sur les seuls criteres utilises par
    auto_prepa (parents, mimeType, name)."""

    def __init__(self, store, suivi_avoir=""):
        self.store = store
        self.suivi_avoir = suivi_avoir
        self.corbeille = []

    def export_media(self, fileId=None, mimeType=None):
        return _FakeExport(self.suivi_avoir)

    def list(self, q="", fields=None, **kwargs):
        resultats = []
        m_parent = re.search(r"'([^']+)' in parents", q)
        m_mime = re.search(r"mimeType='([^']+)'", q)
        m_name = re.search(r"name='([^']+)'", q)
        corbeille_demandee = "trashed=true" in q
        for f in self.store:
            if bool(f.get("trashed")) != corbeille_demandee:
                continue
            if m_parent and m_parent.group(1) not in f.get("parents", []):
                continue
            if m_mime and f.get("mimeType") != m_mime.group(1):
                continue
            if m_name and f.get("name") != m_name.group(1):
                continue
            resultats.append(dict(f))
        return _FakeRequete({"files": resultats})

    def update(self, fileId=None, body=None, **kwargs):
        def _effet():
            if (body or {}).get("trashed"):
                self.corbeille.append(fileId)
                for f in self.store:
                    if f["id"] == fileId:
                        f["trashed"] = True
        return _FakeRequete(effet=_effet)


class _FakeDrive:
    def __init__(self, store, suivi_avoir=""):
        self._files = _FakeFiles(store, suivi_avoir)

    def files(self):
        return self._files

    @property
    def corbeille(self):
        return self._files.corbeille


def _faux_download(drive_svc, file_id, dest):
    with open(dest, "wb") as f:
        f.write(b"%PDF")


class _FakeSortie:
    def __init__(self, stdout):
        self.stdout = stdout


class TestCommandeDejaTraitee(unittest.TestCase):
    def setUp(self):
        self._download = ap.MediaIoBaseDownload
        ap.MediaIoBaseDownload = _FakeDownloader

    def tearDown(self):
        ap.MediaIoBaseDownload = self._download

    def test_bon_archive_et_commande_suivie(self):
        drive = _FakeDrive([
            {"id": "f2", "name": "BonDeCommande_54868421.pdf", "parents": ["id_jour"],
             "mimeType": "application/pdf", **PREPAREE},
        ])
        self.assertTrue(
            ap._commande_deja_traitee(drive, "54868421"))

    def test_bon_archive_mais_generation_echouee(self):
        """PDF archive sans la propriete 'bon genere' : la generation a
        echoue, la commande reste a preparer."""
        drive = _FakeDrive([
            {"id": "f2", "name": "BonDeCommande_54868421.pdf", "parents": ["id_jour"],
             "mimeType": "application/pdf"},
        ])
        self.assertFalse(
            ap._commande_deja_traitee(drive, "54868421"))

    def test_sans_drive(self):
        self.assertFalse(ap._commande_deja_traitee(None, "54868421"))
