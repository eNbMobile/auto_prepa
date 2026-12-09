#!/usr/bin/env python3
"""Tests des stocks insuffisants prévisionnels (calculer_stocks_insuffisants.py).

Lancement : python3 -m unittest discover -s tests
"""
import os
import sys
import unittest
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import calculer_stocks_insuffisants as csi


class TestParserDates(unittest.TestCase):
    def test_plusieurs_dates_triees_sans_doublon(self):
        self.assertEqual(csi.parser_dates("17/11/2026, 16/11/2026;17/11/2026"),
                         [date(2026, 11, 16), date(2026, 11, 17)])

    def test_date_invalide_ou_vide(self):
        with self.assertRaises(ValueError):
            csi.parser_dates("16/11")
        with self.assertRaises(ValueError):
            csi.parser_dates("  ")


class TestJoursParDefaut(unittest.TestCase):
    def test_aujourd_hui_a_j_plus_7(self):
        jours = csi.jours_par_defaut(date(2026, 11, 30))
        self.assertEqual(len(jours), 8)
        self.assertEqual(jours[0], date(2026, 11, 30))
        self.assertEqual(jours[1], date(2026, 12, 1))
        self.assertEqual(jours[-1], date(2026, 12, 7))


class TestTexteJours(unittest.TestCase):
    def test_periode_consecutive(self):
        jours = csi.jours_par_defaut(date(2026, 11, 30))
        self.assertEqual(csi.texte_jours(jours), "30/11/2026 au 07/12/2026")

    def test_jours_saisis(self):
        self.assertEqual(csi.texte_jours([date(2026, 11, 16), date(2026, 11, 17)]),
                         "16/11/2026 & 17/11/2026")
        self.assertEqual(csi.texte_jours([date(2026, 11, 16), date(2026, 11, 18),
                                          date(2026, 11, 19)]),
                         "16/11/2026 & 18/11/2026 & 19/11/2026")


class TestArchiveAJour(unittest.TestCase):
    A = "2026-11-24T21:30:00.000Z"

    def test_aucun_bdc_ni_annulation_apres(self):
        self.assertTrue(csi.archive_a_jour(self.A, ["2026-11-24T18:00:00.000Z"],
                                           "2026-11-24T10:00:00.000Z"))

    def test_nouveau_bdc_ou_annulation_apres(self):
        self.assertFalse(csi.archive_a_jour(self.A, ["2026-11-25T06:00:00.000Z"], None))
        self.assertFalse(csi.archive_a_jour(self.A, [], "2026-11-25T06:00:00.000Z"))
        self.assertFalse(csi.archive_a_jour(None, [], None))


class TestCalcul(unittest.TestCase):
    def test_restant_apres_ventes_cumulees(self):
        stock = {"1": 4.0, "2": 5.0, "3": 0.0, "4": 1.0, "5": 1.0, "6": 0.0}
        classeurs = {"1": "DRIVE EPICERIE", "2": "DRIVE DPH", "3": "DRIVE LIQUIDES",
                     "4": "** DRIVE PRODUIT A ENLEVER **", "5": "**DRIVE DÉLOTAGE**"}
        ventes = [{"1": 2, "2": 1}, {"1": 1, "7": 3}]
        rows = csi.calculer_stock_insuffisant(stock, classeurs, ventes,
                                              {"1", "2", "3", "4", "5", "7"}, {"1": "Lib 1"})
        self.assertEqual([(r[0], r[1], r[2], r[4]) for r in rows],
                         [("1", 4.0, 3, 1.0), ("3", 0.0, 0, 0.0)])
        self.assertEqual(rows[0][7], "Lib 1")

    def test_produits_hors_classeur_exclus(self):
        stock = {"1": 0.0, "2": 0.0, "3": 0.0, "4": 0.0, "5": 0.0, "6": 0.0}
        classeurs = {"1": "DRIVE EPICERIE", "2": "**DRIVE S49 NOEL**",
                     "3": "DRIVE CARTE U DECEMBRE", "4": "DRIVE FRAIS", "5": "DRIVE LGV"}
        rows = csi.calculer_stock_insuffisant(stock, classeurs, [{}], None, {})
        self.assertEqual([r[0] for r in rows], ["1", "2", "3", "5"])

    def test_reserve_au_moins_une_vms(self):
        stock = {"1": 10.0, "2": 10.0, "3": 10.0, "4": 10.0}
        classeurs = {"1": "DRIVE LGV", "2": "DRIVE STOCK MAGASIN",
                     "3": "DRIVE LGV", "4": "DRIVE FRAIS"}
        vms = {"1": 10.0, "2": 8.75, "3": 6.0, "4": 20.0}
        rows = csi.calculer_stock_insuffisant(stock, classeurs, [{"1": 3, "2": 3}], None, {},
                                              vms_reserve=vms)
        # 1 : restant 7 < 0,8×10 ; 2 : restant 7 = 0,8×8,75 (suffisant) ;
        # 3 : 10 >= 0,8×6 ; 4 : hors réserve, seul le seuil compte.
        self.assertEqual([r[0] for r in rows], ["1"])

    def test_cristaline_6x1_5l_toujours_ignoree(self):
        for classeur in ("DRIVE STOCK MAGASIN", "DRIVE LGV", "DRIVE LIQUIDES"):
            rows = csi.calculer_stock_insuffisant({"3274080001005": 0.0},
                                                  {"3274080001005": classeur}, [{}], None, {},
                                                  vms_reserve={"3274080001005": 50.0})
            self.assertEqual(rows, [], classeur)

    def test_rupture_negative_conservee(self):
        rows = csi.calculer_stock_insuffisant({"1": 0.0}, {"1": "DRIVE EPICERIE"}, [{"1": 2}],
                                              None, {})
        self.assertEqual(rows[0][4], -2.0)


class TestSeparerReserve(unittest.TestCase):
    def test_lgv_et_stock_magasin_d_un_cote_reste_de_l_autre_ordre_conserve(self):
        rows = [("3", 1), ("1", 0), ("2", 2), ("5", 0), ("4", 1)]
        classeurs = {"1": "**DRIVE LGV**", "2": "Drive Epicerie", "4": "drive lgv",
                     "5": "**DRIVE STOCK MAGASIN**"}
        reserve, reste = csi.cs.separer_reserve(rows, classeurs)
        self.assertEqual([r[0] for r in reserve], ["1", "5", "4"])
        self.assertEqual([r[0] for r in reste], ["3", "2"])


if __name__ == "__main__":
    unittest.main()
