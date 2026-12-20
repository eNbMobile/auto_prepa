#!/usr/bin/env python3
"""Tests du calcul/dépôt VMS (vms.xlsx) par cumul_ventes_semaine.publier_vms.

Lancement : python3 -m unittest discover -s tests
"""
import os
import sys
import tempfile
import unittest
from datetime import date, timedelta
from unittest import mock

import openpyxl

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import controle_stocks as cs
import cumul_ventes_semaine as cvs


def _export(chemin, gencods):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Gencod", "Stock UC"])
    for g in gencods:
        ws.append([g, 1])
    wb.save(chemin)
    return chemin


class TestPublierVms(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.patch_work_dir = mock.patch.object(cs, "WORK_DIR", self.tmp)
        self.patch_work_dir.start()

    def tearDown(self):
        self.patch_work_dir.stop()

    def test_publie_tous_les_produits_de_lexport(self):
        def _telecharger(nom, dest=None):
            return _export(dest, ["3000000000001", "3000000000002"])

        lundi = date(2026, 12, 14)  # lundi de la semaine qui vient d'être cumulée
        with mock.patch.object(cs, "telecharger_fichier_controle", side_effect=_telecharger) as m_dl, \
             mock.patch.object(cs, "calculer_vms",
                              return_value={"3000000000001": 1.0, "3000000000002": 2.0}) as m_vms, \
             mock.patch.object(cs, "publier_vms_mobudrive") as m_pub:
            cvs.publier_vms(lundi)

        self.assertEqual(m_dl.call_args.args[0], "j.xlsx")
        # La semaine cumulée (celle de `lundi`) doit être incluse dans la
        # moyenne : calculer_vms est donc appelé avec son lundi suivant.
        m_vms.assert_called_once_with(["3000000000001", "3000000000002"],
                                      lundi + timedelta(weeks=1), nb_semaines=3)
        m_pub.assert_called_once_with(["3000000000001", "3000000000002"],
                                      {"3000000000001": 1.0, "3000000000002": 2.0})

    def test_export_introuvable_ne_publie_rien(self):
        with mock.patch.object(cs, "telecharger_fichier_controle", return_value=None), \
             mock.patch.object(cs, "calculer_vms") as m_vms, \
             mock.patch.object(cs, "publier_vms_mobudrive") as m_pub:
            cvs.publier_vms(date(2026, 12, 14))
        m_vms.assert_not_called()
        m_pub.assert_not_called()


if __name__ == "__main__":
    unittest.main()
