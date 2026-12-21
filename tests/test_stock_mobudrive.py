#!/usr/bin/env python3
"""Tests du stock déposé pour l'app MobUDrive (stock_mobudrive.py).

Lancement : python3 -m unittest discover -s tests
"""
import os
import sys
import tempfile
import unittest
from unittest import mock

import openpyxl

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import stock_mobudrive as sm


class FauxDrive:
    def __init__(self, noms):
        self.fichiers = {f"id{i}": n for i, n in enumerate(noms)}
        self.crees, self.maj = [], []

    def files(self):
        return self

    def list(self, q, **_):
        r = mock.Mock()
        r.execute.return_value = {"files": [{"id": i} for i, n in self.fichiers.items()
                                            if f"name='{n}'" in q]}
        return r

    def create(self, body, **_):
        self.crees.append(body["name"])
        return mock.Mock()

    def update(self, fileId, body=None, **kw):
        self.maj.append((self.fichiers[fileId], body, "media_body" in kw))
        return mock.Mock()


def _export(chemin, lignes):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Gencod", "Libellé", "Stock UC", "Classeur"])
    for l in lignes:
        ws.append(l)
    wb.save(chemin)
    return chemin


class TestStockMobUDrive(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.j = _export(os.path.join(self.tmp, "j.xlsx"), [["3000000000001", "A", 1, "DRIVE X"]])
        self.patches = [mock.patch.object(sm.cs, "DRIVE_BONS_FOLDER_ID", "bons"),
                        mock.patch.object(sm.cs, "WORK_DIR", self.tmp),
                        mock.patch("googleapiclient.http.MediaFileUpload")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def _publier(self, noms):
        drive = FauxDrive(noms)
        with mock.patch.object(sm.cs, "_get_drive_service", return_value=drive):
            self.assertTrue(sm.publier(self.j))
        return drive

    def test_dossier_passe_en_parametre(self):
        # controle_stocks.py lancé en script : config chargée dans __main__,
        # le module importé par stock_mobudrive n'a pas l'identifiant.
        drive = FauxDrive([])
        with mock.patch.object(sm.cs, "DRIVE_BONS_FOLDER_ID", ""), \
             mock.patch.object(sm.cs, "_get_drive_service", return_value=drive):
            self.assertFalse(sm.publier(self.j))
            self.assertTrue(sm.publier(self.j, "bons"))
        self.assertEqual(drive.crees, ["stock.xlsx"])

    def test_cree_stock_xlsx(self):
        drive = self._publier(["bon_x.txt"])
        self.assertEqual((drive.crees, drive.maj), (["stock.xlsx"], []))

    def test_ancien_stock_xlsx_a_la_corbeille(self):
        drive = self._publier(["stock.xlsx", "bon_x.txt"])
        self.assertEqual(drive.maj, [("stock.xlsx", {"trashed": True}, False)])
        self.assertEqual(drive.crees, ["stock.xlsx"])

    def test_tous_les_produits_conserves(self):
        # Aucune sélection par classeur ici (contrairement au contrôle de
        # stocks) : stock.xlsx MobUDrive doit contenir tous les produits de
        # l'export, classeur exclu ou absent compris.
        src = _export(os.path.join(self.tmp, "src.xlsx"), [
            ["3000000000001", "A", 1, "DRIVE EPICERIE"],
            ["3000000000002", "B", 2, "**DRIVE DÉLOTAGE**"],
            ["3000000000003", "C", 3, "**DRIVE LGV**"],
            ["3000000000004", "D", 4, "** DRIVE PRODUIT A ENLEVER **"],
            ["3000000000005", "E", 5, "**DRIVE STOCK MAGASIN**"],
            ["3000000000006", "F", 6, ""],
            ["3000000000007", "G", 7, "DRIVE DPH"],
        ])
        sortie = sm.ecrire_stock(src, os.path.join(self.tmp, "out.xlsx"))
        wb = openpyxl.load_workbook(sortie)
        lignes = [r[0].value for r in wb.active.iter_rows()]
        self.assertEqual(lignes[0], "Gencod;Stock UC")
        self.assertEqual(set(lignes[1:]), {
            "3000000000001;1", "3000000000002;2", "3000000000003;3",
            "3000000000004;4", "3000000000005;5", "3000000000006;6",
            "3000000000007;7"})

    def test_publier_soir_bout_en_bout(self):
        # Non-régression : publier_soir() téléchargeait j1.xlsx, le filtrait
        # déjà une fois (ecrire_stock_soir) puis publier() le refiltrait —
        # lire_stock() ne retrouvait plus la colonne "Gencod" dans ce format
        # déjà filtré ("Gencod;Stock UC" en une seule cellule) et levait
        # ValueError. publier() doit filtrer l'export brut une seule fois.
        j1 = _export(os.path.join(self.tmp, "j1.xlsx"), [
            ["3000000000001", "A", 10, "DRIVE X"],
            ["3000000000002", "B", 5, "DRIVE X"],
        ])
        drive = FauxDrive([])
        with mock.patch.object(sm.cs, "telecharger_fichier_controle", return_value=j1), \
             mock.patch.object(sm.cs, "_get_drive_service", return_value=drive):
            self.assertTrue(sm.publier_soir({"3000000000001": 4}))
        self.assertEqual(drive.crees, ["stock.xlsx"])
        wb = openpyxl.load_workbook(os.path.join(self.tmp, "stock_mobudrive.xlsx"))
        lignes = [r[0].value for r in wb.active.iter_rows()]
        self.assertEqual(set(lignes[1:]), {"3000000000001;6", "3000000000002;5"})

    def test_stock_soir(self):
        matin = os.path.join(self.tmp, "matin.xlsx")
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["Gencod", "Libellé", "Stock UC", "Classeur"])
        ws.append(["3000000000001", "A", 10, "DRIVE X"])
        ws.append([3000000000002, "B", "5,5", "DRIVE X"])
        ws.append(["3000000000003", "C", 2, "DRIVE X"])
        wb.save(matin)
        sortie = sm.ecrire_stock_soir(matin, {"3000000000001": 4, "3000000000002": 1,
                                              "3000000000009": 3},
                                      os.path.join(self.tmp, "soir.xlsx"))
        wb = openpyxl.load_workbook(sortie)
        lignes = [r[0].value for r in wb.active.iter_rows()]
        self.assertEqual(lignes[0], "Gencod;Stock UC")
        self.assertEqual(set(lignes[1:]), {
            "3000000000001;6", "3000000000002;4.5", "3000000000003;2"})


if __name__ == "__main__":
    unittest.main()
