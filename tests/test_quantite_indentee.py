#!/usr/bin/env python3
"""
Ventes du jour : la quantité d'une ligne de BonDeCommande doit être lue même
quand pdftotext l'indente de plus de 8 espaces (page plus large) — sinon la
ligne est comptée pour 1 au lieu de sa quantité réelle.

Lancement : python3 -m unittest discover -s tests
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import controle_stocks as cs


def _bloc(indent_qty, qty, gencod, libelle="Produit test 1L"):
    return (
        " " * indent_qty + str(qty) + " " * 46 + libelle + " " * 16 + "dont TVA\n"
        + " " * 30 + gencod + " " * 13 + "2.26 €/L" + " " * 60 + "0.12 €\n"
    )


class TestQuantiteIndentee(unittest.TestCase):
    def test_indentation_habituelle(self):
        v, _ = cs.extraire_ventes_pdf(_bloc(5, 2, "3000000000001"), None)
        self.assertEqual(v, {"3000000000001": 2})

    def test_indentation_9_espaces(self):
        v, _ = cs.extraire_ventes_pdf(_bloc(9, 2, "3000000000001"), None)
        self.assertEqual(v, {"3000000000001": 2})

    def test_cumul_sur_deux_bons(self):
        v1, _ = cs.extraire_ventes_pdf(_bloc(9, 2, "3000000000001"), None)
        v2, _ = cs.extraire_ventes_pdf(_bloc(5, 1, "3000000000001"), None)
        self.assertEqual(v1["3000000000001"] + v2["3000000000001"], 3)


if __name__ == "__main__":
    unittest.main()
