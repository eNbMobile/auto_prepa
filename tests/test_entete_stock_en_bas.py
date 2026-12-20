#!/usr/bin/env python3
"""Un export de stock trié à la main peut avoir sa ligne d'en-tête en bas :
lire_stock et ecrire_stock doivent quand même lire toutes les lignes."""
import os
import sys
import tempfile
import unittest

import openpyxl

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import controle_stocks as cs
import stock_mobudrive as sm

ENTETE = ["N° article", "Gencod", "Libellé étiquette", "Classeur", "Stock UC"]


def _xlsx(chemin, lignes):
    wb = openpyxl.Workbook()
    for l in lignes:
        wb.active.append(l)
    wb.save(chemin)


class TestEnteteEnBas(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.src = os.path.join(self.tmp.name, "j1.xlsx")
        _xlsx(self.src, [
            ["1", "3000000000001", "PRODUIT A", "DRIVE EPICERIE", 5],
            ["2", "3000000000002", "PRODUIT B", "DRIVE DPH", 7],
            ENTETE,
        ])

    def tearDown(self):
        self.tmp.cleanup()

    def test_lire_stock(self):
        stock, libelles, classeurs = cs.lire_stock(self.src)
        self.assertEqual(stock, {"3000000000001": 5.0, "3000000000002": 7.0})
        self.assertEqual(classeurs["3000000000002"], "DRIVE DPH")

    def test_ecrire_stock(self):
        sortie = os.path.join(self.tmp.name, "stock.xlsx")
        sm.ecrire_stock(self.src, sortie, {"3000000000001": 2})
        wb = openpyxl.load_workbook(sortie)
        lignes = [r[0].value for r in wb.active.iter_rows()]
        self.assertEqual(lignes[0], "Gencod;Stock UC")
        self.assertEqual(set(lignes[1:]), {"3000000000001;3", "3000000000002;7"})


if __name__ == "__main__":
    unittest.main()
