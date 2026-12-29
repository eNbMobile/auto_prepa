#!/usr/bin/env python3
"""Liste des produits R1 : colonne « Adresse » de l'export de stock d'abord,
gencod_adresses.csv seulement si aucun export ne la contient."""
import contextlib
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

import openpyxl

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import controle_stocks as cs

A, B, C, D = "3000000000011", "3000000000028", "3000000000035", "3000000000042"
CSV = f"{D};R1-AA-1-1\n{A};M2-BB-1-1\n"


class TestAdressesExport(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dossier = tmp.name
        p = mock.patch.multiple(cs, _R1_EXPORT=None, DRIVE_CONTROLE_FOLDER_ID="",
                                _lire_config_drive=mock.Mock(return_value=CSV))
        p.start()
        self.addCleanup(p.stop)

    def _xlsx(self, nom, lignes, adresse=True):
        wb = openpyxl.Workbook()
        wb.active.append(["Gencod", "Stock UC"] + (["Adresse"] if adresse else []))
        for l in lignes:
            wb.active.append(l)
        chemin = os.path.join(self.dossier, nom)
        wb.save(chemin)
        return chemin

    def _r1(self, *chemins):
        with contextlib.redirect_stdout(io.StringIO()):
            if chemins:
                cs.utiliser_adresses_exports(*chemins)
            return cs.charger_gencods_r1()

    def test_export_prioritaire_et_adresse_vide_gardee(self):
        x = self._xlsx("j.xlsx", [[A, 1, "R1-GG-1-1"], [B, 1, None], [C, 1, "M2-AA-1-1"]])
        self.assertEqual(self._r1(x), {A, B})

    def test_colonne_absente_de_j_lue_dans_j1(self):
        j = self._xlsx("j.xlsx", [[A, 1]], adresse=False)
        j1 = self._xlsx("j1.xlsx", [[A, 1, "R1-GG-1-1"]])
        self.assertEqual(self._r1(j, j1), {A})

    def test_export_le_plus_recent_l_emporte(self):
        j = self._xlsx("j.xlsx", [[A, 1, "M2-AA-1-1"], [B, 1, "R1-GG-1-1"]])
        j1 = self._xlsx("j1.xlsx", [[A, 1, "R1-GG-1-1"]])
        self.assertEqual(self._r1(j, j1), {B})

    def test_sans_colonne_ou_colonne_vide_csv(self):
        for x in (self._xlsx("a.xlsx", [[A, 1]], adresse=False), self._xlsx("b.xlsx", [[A, 1, None]])):
            self.assertEqual(self._r1(x), {D})

    def test_script_sans_export_le_cherche_sur_drive_une_fois(self):
        x = self._xlsx("j1.xlsx", [[A, 1, "R1-GG-1-1"]])
        lecture = mock.Mock(side_effect=lambda nom, dest: x if nom == "j1.xlsx" else None)
        with mock.patch.multiple(cs, DRIVE_CONTROLE_FOLDER_ID="d", telecharger_fichier_controle=lecture):
            self.assertEqual(self._r1(), {A})
            self.assertEqual(self._r1(), {A})
        self.assertEqual(lecture.call_count, 2)


if __name__ == "__main__":
    unittest.main()
