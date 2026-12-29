#!/usr/bin/env python3
"""Écarts de stock dus aux substitutions : quantités lues dans les manquants
archivés, colonne « Cause » du PDF, produits sans classeur contrôlés."""
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from unittest import mock

import openpyxl

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import controle_stocks as cs
import manquants

CSV = """Client;Ean;Libellé;Quantité à collecter;Quantité collectée;Type;Ean substituant ;Libellé substituant;Quantité substitution
X;3000000000999;A;1;0;Substitution;3000000000011;B;1
X;3000000000998;C;2;0;Substitution;3000000000011;B;2
X;3000000000997;D;1;0;Rupture;;;
"""
A, B, C, D = "3000000000011", "3000000000028", "3000000000035", "3000000000042"


class TestQuantites(unittest.TestCase):
    def test_total_par_substituant(self):
        with tempfile.TemporaryDirectory() as tmp:
            chemin = os.path.join(tmp, "m.csv")
            with open(chemin, "w", encoding="utf-8") as f:
                f.write(CSV)
            lignes = manquants.lire_manquants(chemin)
        self.assertEqual(manquants.quantites_substituees(lignes), {A: 3})

    def test_lecture_drive_sur_deux_jours(self):
        """Jour 1 lu, jour 2 sans fichier : seules les quantités du jour 1."""
        svc = mock.MagicMock()
        svc.files().list().execute.side_effect = [
            {"files": [{"id": "x", "name": "manquants_28_12.csv"}]}, {"files": []}]

        class Telechargement:
            def __init__(self, f, _requete):
                self.f = f

            def next_chunk(self):
                self.f.write(CSV.encode("utf-8"))
                return None, True

        sortie = io.StringIO()
        with mock.patch.object(cs, "_get_drive_service", return_value=svc), \
                mock.patch.object(cs, "DRIVE_CONFIG_FOLDER_ID", "racine"), \
                mock.patch.object(cs, "_trouver_dossier_drive", return_value="d"), \
                mock.patch("googleapiclient.http.MediaIoBaseDownload", Telechargement), \
                contextlib.redirect_stdout(sortie):
            self.assertEqual(cs.charger_substitutions([date(2026, 12, 28), date(2026, 12, 29)]), {A: 3})
        self.assertIn("Pas de manquants du 29/12/2026", sortie.getvalue())

    def test_drive_inaccessible_ne_bloque_pas(self):
        for effet in ({"return_value": None}, {"side_effect": RuntimeError("identifiant")}):
            sortie = io.StringIO()
            with mock.patch.object(cs, "_get_drive_service", **effet), \
                    contextlib.redirect_stdout(sortie):
                self.assertEqual(cs.charger_substitutions([date(2026, 12, 28)]), {})
            self.assertNotIn("identifiant", sortie.getvalue())


class TestControle(unittest.TestCase):
    def test_controle_complet(self):
        """A : écart de substitution ; B : écart sans cause ; C et D :
        sans classeur, contrôlés comme les autres."""
        def xlsx(nom, stocks):
            wb = openpyxl.Workbook()
            wb.active.append(["Gencod", "Libellé étiquette", "Classeur", "Stock UC"])
            for g, classeur, q in stocks:
                wb.active.append([g, f"PRODUIT {g[-2:]}", classeur, q])
            wb.save(nom)

        origine = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(tmp)
            try:
                cl = "DRIVE EPICERIE"
                xlsx("j1.xlsx", [(A, cl, 50), (B, cl, 50), (C, "", 50), (D, "", 50)])
                xlsx("j.xlsx", [(A, cl, 45), (B, cl, 49), (C, "", 49), (D, "", 1)])
                envoi = mock.Mock()
                with mock.patch.multiple(
                        cs, _charger_config=mock.DEFAULT, upload_to_archive=mock.DEFAULT,
                        charger_libelles_dict=mock.Mock(return_value={}),
                        generer_ventes=mock.Mock(side_effect=[({A: 2}, {}), ({}, {}), ({}, {})]),
                        charger_gencods_r1=mock.Mock(return_value={A, B, C, D}),
                        charger_substitutions=mock.Mock(return_value={A: 3, C: 1}),
                        calculer_vms=mock.Mock(return_value={}),
                        _j_importe_aujourdhui=mock.Mock(return_value=False),
                        envoyer_email_pdf=envoi), \
                        mock.patch.dict(sys.modules, {"stock_mobudrive": mock.Mock()}), \
                        mock.patch.object(sys, "argv", ["x", "j1.xlsx", "j.xlsx", "--date", "28/12/2026"]), \
                        contextlib.redirect_stdout(io.StringIO()):
                    cs.main()
                pdf, nb = envoi.call_args.args[0], envoi.call_args.args[4]
                texte = subprocess.run(["pdftotext", "-layout", pdf, "-"],
                                       capture_output=True, text=True).stdout
            finally:
                os.chdir(origine)
        self.assertEqual(nb, 4)
        self.assertIn("Cause", texte)
        self.assertEqual(texte.count("Substitution :"), 2)
        self.assertIn("Substitution : 3", texte)
        self.assertIn(C, texte)
        self.assertIn(D, texte)
        self.assertEqual(envoi.call_args.args[7], 0)  # pas en stocks insuffisants


if __name__ == "__main__":
    unittest.main()
