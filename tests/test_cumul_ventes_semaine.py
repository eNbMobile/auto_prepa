#!/usr/bin/env python3
"""Tests du calcul/dépôt VMS (vms.xlsx) par cumul_ventes_semaine.publier_vms.

Lancement : python3 -m unittest discover -s tests
"""
import os
import sys
import unittest
from datetime import date, timedelta
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import controle_stocks as cs
import cumul_ventes_semaine as cvs


class TestPublierVms(unittest.TestCase):
    def test_publie_les_produits_r1(self):
        lundi = date(2026, 12, 14)  # lundi de la semaine qui vient d'être cumulée
        gencods_r1 = {"3000000000002", "3000000000001"}
        with mock.patch.object(cs, "charger_gencods_r1", return_value=gencods_r1), \
             mock.patch.object(cs, "calculer_vms",
                              return_value={"3000000000001": 1.0, "3000000000002": 2.0}) as m_vms, \
             mock.patch.object(cs, "publier_vms_mobudrive") as m_pub:
            cvs.publier_vms(lundi)

        # La semaine cumulée (celle de `lundi`) doit être incluse dans la
        # moyenne : calculer_vms est donc appelé avec son lundi suivant, et
        # avec les gencods R1 triés — gencod_adresses.csv (dossier Drive
        # MobUDrive_Config), sans aucun accès au dossier Contrôle de Stocks.
        m_vms.assert_called_once_with(["3000000000001", "3000000000002"],
                                      lundi + timedelta(weeks=1), nb_semaines=3)
        m_pub.assert_called_once_with(["3000000000001", "3000000000002"],
                                      {"3000000000001": 1.0, "3000000000002": 2.0})

    def test_gencod_adresses_introuvable_ne_publie_rien(self):
        with mock.patch.object(cs, "charger_gencods_r1", return_value=None), \
             mock.patch.object(cs, "calculer_vms") as m_vms, \
             mock.patch.object(cs, "publier_vms_mobudrive") as m_pub:
            cvs.publier_vms(date(2026, 12, 14))
        m_vms.assert_not_called()
        m_pub.assert_not_called()


if __name__ == "__main__":
    unittest.main()
