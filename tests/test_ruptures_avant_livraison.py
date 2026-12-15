#!/usr/bin/env python3
"""Tests des ruptures avant mise en rayon (ruptures_avant_livraison.py).

Lancement : python3 -m unittest discover -s tests
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import ruptures_avant_livraison as ral


class TestCalculerRestants(unittest.TestCase):
    def test_seuil_et_negatifs(self):
        stock = {"1": 10.0, "2": 3.0, "3": 2.0, "4": 0.0}
        ventes = {"1": 2, "2": 2, "3": 5, "5": 1}
        self.assertEqual(ral.calculer_restants(stock, ventes, 1),
                         [("3", 2.0, 5, -3.0), ("5", 0.0, 1, -1.0), ("2", 3.0, 2, 1.0)])

    def test_produit_non_vendu_ignore(self):
        self.assertEqual(ral.calculer_restants({"4": 0.0}, {}, 1), [])


if __name__ == "__main__":
    unittest.main()
