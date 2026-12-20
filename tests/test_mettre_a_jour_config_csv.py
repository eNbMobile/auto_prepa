#!/usr/bin/env python3
"""
Tests de la fusion gencod_nomenclatures.csv / gencod_adresses.csv à partir
d'un export complet de la base de stock (export_tout_ulis, ~400k lignes).

Lancement : python3 -m unittest discover -s tests
"""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import mettre_a_jour_config_csv as maj


class TestCles(unittest.TestCase):
    def test_cle_normalise_les_zeros_de_tete(self):
        self.assertEqual(maj._cle("054050051"), maj._cle("54050051"))

    def test_cles_existantes(self):
        contenu = "3162900000089;010501050505050505\n0003162900000090;010501050505050505\n"
        cles = maj._cles_existantes(contenu)
        self.assertIn(maj._cle("3162900000089"), cles)
        self.assertIn(maj._cle("3162900000090"), cles)


class TestNouvellesLignesNomenclature(unittest.TestCase):
    def test_gencod_absent_ajoute(self):
        export = {"3162900000099": "010501050505050505"}
        nouvelles, conflits = maj._nouvelles_lignes_nomenclature(
            export, "3162900000089;010501050505050505\n")
        self.assertEqual(nouvelles, ["3162900000099;010501050505050505"])
        self.assertEqual(conflits, 0)

    def test_gencod_deja_present_non_touche(self):
        export = {"3162900000089": "999999999999999999"}
        nouvelles, conflits = maj._nouvelles_lignes_nomenclature(
            export, "3162900000089;010501050505050505\n")
        self.assertEqual(nouvelles, [])
        self.assertEqual(conflits, 0)

    def test_gencod_avec_zeros_de_tete_deja_present_non_touche(self):
        export = {"054050051": "010501050505050505"}
        nouvelles, conflits = maj._nouvelles_lignes_nomenclature(
            export, "54050051;999999999999999999\n")
        self.assertEqual(nouvelles, [])

    def test_ancien_fichier_jamais_tronque(self):
        # Rien dans l'export pour ce gencod : l'information doit être
        # conservée (ce test documente juste que la fonction ne regarde que
        # les gencods de l'export, elle ne touche jamais au contenu existant).
        ancien = "1111111111111;010501050505050505\n"
        nouvelles, _ = maj._nouvelles_lignes_nomenclature({}, ancien)
        self.assertEqual(nouvelles, [])


class TestNouvellesLignesAdresses(unittest.TestCase):
    def test_gencod_absent_ajoute_toutes_ses_adresses(self):
        export = {"3162900000099": {"R1-AA-1-1", "M2-BB-2-2"}}
        nouvelles = maj._nouvelles_lignes_adresses(export, "")
        self.assertEqual(
            set(nouvelles), {"3162900000099;R1-AA-1-1", "3162900000099;M2-BB-2-2"})

    def test_gencod_deja_present_non_touche_meme_avec_nouvelle_adresse(self):
        export = {"3162900000089": {"M2-ZZ-9-9"}}
        nouvelles = maj._nouvelles_lignes_adresses(
            export, "3162900000089;R1-AA-1-1\r\n")
        self.assertEqual(nouvelles, [])


class TestAjouterLignesCrlf(unittest.TestCase):
    def test_respecte_le_crlf(self):
        appels = {}

        def fausse_lire(nom):
            return "3162900000089;R1-AA-1-1\r\n"

        def fausse_ecrire(nom, contenu):
            appels[nom] = contenu
            return True

        ancien_lire, ancien_ecrire = maj.cs._lire_config_drive, maj.cs.ecrire_config_drive
        maj.cs._lire_config_drive = fausse_lire
        maj.cs.ecrire_config_drive = fausse_ecrire
        try:
            ok = maj._ajouter_lignes_crlf(
                "gencod_adresses.csv", ["3162900000099;M2-BB-2-2"])
        finally:
            maj.cs._lire_config_drive, maj.cs.ecrire_config_drive = ancien_lire, ancien_ecrire

        self.assertTrue(ok)
        self.assertEqual(
            appels["gencod_adresses.csv"],
            "3162900000089;R1-AA-1-1\r\n3162900000099;M2-BB-2-2\r\n")


class TestLireExport(unittest.TestCase):
    def test_colonnes_detectees_et_lignes_filtrees(self):
        try:
            from openpyxl import Workbook
        except ImportError:
            self.skipTest("openpyxl indisponible")

        wb = Workbook()
        ws = wb.active
        ws.append(["A Four.", "Code Nomenclature", "Gencod", "Libellé étiquette",
                   "Classeur", "Statut Pub", "Echec Pub", "Date Maj Pub", "Prix Vte",
                   "Stock UC", "Stock BC", "Date vte", "Date liv.", "Adresse",
                   "Stk dispo Pub BC", "PLU Bal."])
        # ligne complète, à retenir
        ws.append(["00001", "010501050505050505", "3162900000089", "PRODUIT A",
                   "", "Actif", "", "", 1.0, 1, 1, "", "", "M2-AA-1-1", "", 0])
        # pas de gencod : ignorée
        ws.append(["00001", "010501050505050505", "", "SANS GENCOD",
                   "", "Article inactif", "", "", 0, "", "", "", "", "", "", 0])
        # gencod sans adresse ni nomenclature exploitable : pas d'entrée créée
        ws.append(["00001", "", "3162900000090", "SANS NOMENCLATURE NI ADRESSE",
                   "", "", "", "", 0, "", "", "", "", "", "", 0])
        with tempfile.TemporaryDirectory() as tmp:
            chemin = os.path.join(tmp, "export.xlsx")
            wb.save(chemin)
            nomenclatures, adresses, n_lignes = maj._lire_export(chemin)

        self.assertEqual(n_lignes, 3)
        self.assertEqual(nomenclatures, {"3162900000089": "010501050505050505"})
        self.assertEqual(adresses, {"3162900000089": {"M2-AA-1-1"}})


if __name__ == "__main__":
    unittest.main()
