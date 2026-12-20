#!/usr/bin/env python3
"""
Tests du depot/retrait d'une copie de bon_prepa_NUMERO.txt dans le dossier
Drive PC_Bons (DRIVE_PC_BONS_FOLDER_ID), en plus du depot habituel dans
MobUDrive_Bons (DRIVE_BONS_FOLDER_ID) lu par l'appli de prepa.

Lancement : python3 -m unittest discover -s tests
"""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import auto_prepa as ap

BONS_ID = "id_bons"
PC_BONS_ID = "id_pc_bons"


class _Requete:
    def __init__(self, resultat):
        self._resultat = resultat

    def execute(self):
        return self._resultat


class _FakeFiles:
    """Mini moteur Drive : un fichier existant par (nom, dossier parent)."""

    def __init__(self, existants=None):
        # {(nom, parent_id): file_id}
        self.existants = dict(existants or {})
        self.crees = []     # (nom, parent_id)
        self.maj = []       # file_id
        self.supprimes = []  # file_id

    def get(self, fileId=None, fields=None):
        return _Requete({"id": fileId})

    def list(self, q=None, fields=None):
        nom = q.split("name='", 1)[1].split("'", 1)[0]
        parent = q.split(" in parents", 1)[0].rsplit("'", 2)[1]
        file_id = self.existants.get((nom, parent))
        return _Requete({"files": [{"id": file_id}] if file_id else []})

    def create(self, body=None, media_body=None, fields=None):
        self.crees.append((body["name"], body["parents"][0]))
        return _Requete({"id": "nouveau"})

    def update(self, fileId=None, body=None, media_body=None):
        self.maj.append(fileId)
        return _Requete({})

    def delete(self, fileId=None):
        self.supprimes.append(fileId)
        return _Requete({})


class _FakeDrive:
    def __init__(self, existants=None):
        self._files = _FakeFiles(existants)

    def files(self):
        return self._files


class TestUploadBonDoubleDepot(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.NamedTemporaryFile(
            suffix=".txt", delete=False, mode="w")
        self._tmp.write("contenu")
        self._tmp.close()
        self.addCleanup(os.remove, self._tmp.name)
        self._bons = ap.DRIVE_BONS_FOLDER_ID
        self._pc_bons = ap.DRIVE_PC_BONS_FOLDER_ID
        ap.DRIVE_BONS_FOLDER_ID = BONS_ID
        ap.DRIVE_PC_BONS_FOLDER_ID = PC_BONS_ID

    def tearDown(self):
        ap.DRIVE_BONS_FOLDER_ID = self._bons
        ap.DRIVE_PC_BONS_FOLDER_ID = self._pc_bons

    def test_upload_sans_folder_id_vise_le_dossier_par_defaut(self):
        drive = _FakeDrive()
        self.assertTrue(ap.upload_bon(drive, self._tmp.name))
        self.assertEqual(drive.files().crees,
                         [(os.path.basename(self._tmp.name), BONS_ID)])

    def test_upload_avec_folder_id_vise_pc_bons(self):
        drive = _FakeDrive()
        self.assertTrue(ap.upload_bon(drive, self._tmp.name, PC_BONS_ID))
        self.assertEqual(drive.files().crees,
                         [(os.path.basename(self._tmp.name), PC_BONS_ID)])

    def test_upload_ecrase_si_deja_present_dans_pc_bons(self):
        nom = os.path.basename(self._tmp.name)
        drive = _FakeDrive({(nom, PC_BONS_ID): "existant"})
        self.assertTrue(ap.upload_bon(drive, self._tmp.name, PC_BONS_ID))
        self.assertEqual(drive.files().maj, ["existant"])
        self.assertEqual(drive.files().crees, [])

    def _parallele(self, drive):
        anciens = (ap._CREDS, ap._service_parallele)
        ap._CREDS = "creds"
        ap._service_parallele = lambda nom, version, defaut: defaut
        self.addCleanup(lambda: (setattr(ap, "_CREDS", anciens[0]),
                                 setattr(ap, "_service_parallele", anciens[1])))

    def test_upload_parallele_cree_directement(self):
        drive = _FakeDrive()
        self._parallele(drive)
        self.assertTrue(ap.upload_bon(drive, self._tmp.name))
        self.assertEqual(drive.files().crees, [(os.path.basename(self._tmp.name), BONS_ID)])
        self.assertEqual(drive.files().maj, [])

    def test_upload_parallele_retire_l_ancien_depot(self):
        nom = os.path.basename(self._tmp.name)
        drive = _FakeDrive({(nom, BONS_ID): "existant"})
        self._parallele(drive)
        self.assertTrue(ap.upload_bon(drive, self._tmp.name))
        self.assertEqual(drive.files().crees, [(nom, BONS_ID)])
        self.assertEqual(drive.files().maj, ["existant"])  # mis a la corbeille


class TestSupprimerBonsDrivePcBons(unittest.TestCase):
    def setUp(self):
        self._bons = ap.DRIVE_BONS_FOLDER_ID
        self._pc_bons = ap.DRIVE_PC_BONS_FOLDER_ID
        ap.DRIVE_BONS_FOLDER_ID = BONS_ID
        ap.DRIVE_PC_BONS_FOLDER_ID = PC_BONS_ID

    def tearDown(self):
        ap.DRIVE_BONS_FOLDER_ID = self._bons
        ap.DRIVE_PC_BONS_FOLDER_ID = self._pc_bons

    def test_supprime_bon_prepa_dans_les_deux_dossiers(self):
        drive = _FakeDrive({
            ("bon_prepa_123.txt", BONS_ID): "f1",
            ("bon_anticipation_123.txt", BONS_ID): "f2",
            ("bon_prepa_123.txt", PC_BONS_ID): "f3",
        })
        ap._supprimer_bons_drive(drive, "123")
        self.assertEqual(sorted(drive.files().supprimes), ["f1", "f2", "f3"])

    def test_pc_bons_non_configure_ne_plante_pas(self):
        ap.DRIVE_PC_BONS_FOLDER_ID = ""
        drive = _FakeDrive({("bon_prepa_123.txt", BONS_ID): "f1"})
        ap._supprimer_bons_drive(drive, "123")
        self.assertEqual(drive.files().supprimes, ["f1"])


if __name__ == "__main__":
    unittest.main()
