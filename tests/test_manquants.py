import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import manquants as m

ENTETE = ("Numéro court;Client;Première Commande;Statut;Heure de remise;Ean;Libellé;Promo;"
          "Substitution autorisée;Prix unitaire;Préparateur Collecte;Quantité à collecter;"
          "Quantité collectée;Poids à collecter;Poids collecté;Type;Ean substituant ;"
          "Libellé substituant;Quantité substitution;Quantité rupture;Prix unitaire substituant")
LIGNES = [
    "A1;X;Non;À retirer;16h00;3000000000017;Produit A 200g;;Non;€10.00/kg;PREP UN;2;0;;;Substitution;1;B;2;;1",
    "A2;Y;Non;À retirer;16h00;3000000000017;Produit A 200g;;Non;€10.00/kg;prep deux;1;0;;;Rupture;;;;1;",
    "A2;Y;Non;À retirer;16h00;3000000000024;Produit B Natur'&amp;Oui 85g;Promo;Non;€5.00;PREP UN;3;1;;;Rupture;;;;2;",
    "A3;Z;Non;À retirer;16h00;2000000000008;Viande;;Non;€20.00/kg;PREP DEUX;1;0;0.5 kg;;Rupture;;;;1;",
    "A3;Z;Non;À retirer;16h00;3000000000031;Complet;;Non;€1.00;PREP UN;2;2;;;Rupture;;;;;",
    "A3;Z;Non;À retirer;16h00;3000000000048;Cookie x3;;Non;€13.34/kg;PREP UN;1;0;;;Rupture;;;;1;",
]
REPARTITION = (
    "Prénom,Adresses,Nomenclatures\r\n"
    'ANNA,"de AA-1 à 3, AA13, HH-3-1, 2","0105012500 CONFITURES\n010502000000000000 SUCRÉ"\r\n'
    'BRUNO,"HH-3-3 à 5, HH-4","010501251500000000 CONFITURES (partie)"\r\n'
    "CLARA,BB-1,\r\n"
    ",,\r\n")


class TestManquants(unittest.TestCase):
    def _fichier(self):
        f = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, encoding="utf-8-sig")
        f.write("\r\n".join([ENTETE] + LIGNES) + "\r\n")
        f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name

    def test_regroupement_et_prix(self):
        produits = m.regrouper(m.lire_manquants(self._fichier()))
        a = produits["3000000000017"]
        self.assertEqual(a["qte"], 3)
        self.assertEqual(a["types"], {"Substitution": 2, "Rupture": 1})
        self.assertAlmostEqual(a["prix"], 2.0)
        b = produits["3000000000024"]  # « &amp; » ne décale plus les colonnes
        self.assertEqual(b["qte"], 2)
        self.assertEqual(b["libelle"], "Produit B Natur'&Oui 85g")
        self.assertAlmostEqual(produits["2000000000008"]["prix"], 10.0)
        self.assertNotIn("3000000000031", produits)  # tout collecté
        self.assertIsNone(produits["3000000000048"]["prix"])

    def test_lire_adresses(self):
        lire = lambda t: m.lire_adresses(t)[0]
        self.assertEqual(lire("de AA-1 à 3, AA-13, AA19"), ["AA-1", "AA-2", "AA-3", "AA-13", "AA-19"])
        self.assertEqual(lire("HH-4, HH-3-1, 2, 3, MM-1-1, 2"),
                         ["HH-4", "HH-3-1", "HH-3-2", "HH-3-3", "MM-1-1", "MM-1-2"])
        self.assertEqual(lire("II-5-1 à 3, II-6"), ["II-5-1", "II-5-2", "II-5-3", "II-6"])
        self.assertEqual(m.lire_adresses("AA-1, n'importe quoi, AA-3"), (["AA-1", "AA-3"], 1))

    def test_personne_produit(self):
        rep = m.lire_repartition(REPARTITION)
        self.assertEqual(rep["prenoms"], ["ANNA", "BRUNO", "CLARA"])
        qui = lambda a, n=None: m.personne_produit(rep, a, n)
        self.assertEqual(qui("M2-AA-13-11"), "ANNA")
        self.assertEqual(qui("M2-HH-3-2"), "ANNA")
        self.assertEqual(qui("M2-HH-3-4"), "BRUNO")
        # L'adresse attribuée prime sur la nomenclature.
        self.assertEqual(qui("M2-BB-1-9", "010501251505050505"), "CLARA")
        # Allée centrale, réserve, sans adresse, tête de gondole : nomenclature,
        # code le plus précis d'abord.
        for adresse in (None, "M1-PP-2-1", "R1-AA-1-3", "M2-HH-9-4"):
            self.assertEqual(qui(adresse, "010501250505050505"), "ANNA")
            self.assertEqual(qui(adresse, "010501251505050505"), "BRUNO")
            self.assertIsNone(qui(adresse, "022529000000000000"))
        self.assertIsNone(qui("M2-HH-3-9"))

    def test_repartition_invalide(self):
        with self.assertRaises(ValueError):
            m.lire_repartition("a,b\r\n1,2\r\n")
        with self.assertRaises(ValueError):
            m.lire_repartition("Prénom,Adresses,Nomenclatures\r\n,,\r\n")

    def _groupes(self):
        produits = m.regrouper(m.lire_manquants(self._fichier()))
        rayons = {"3000000000024": "J", "2000000000008": "P"}
        return m.par_personne(
            produits, m.lire_repartition(REPARTITION),
            {"3000000000017": "M2-HH-4-1", "2000000000008": "M2-KK-1-1"},
            {"3000000000048": "010502100505050505"},
            lambda e: rayons.get(e, m.SANS_RAYON))

    def test_par_personne(self):
        groupes = self._groupes()
        # Ordre de la feuille, sans les personnes sans manquant ; boucherie
        # écartée ; ELDPH sans personne à la fin.
        self.assertEqual({k: [p["ean"] for p in v] for k, v in groupes.items()},
                         {"ANNA": ["3000000000048"], "BRUNO": ["3000000000017"],
                          m.A_ATTRIBUER: ["3000000000024"]})
        self.assertEqual(list(groupes), ["ANNA", "BRUNO", m.A_ATTRIBUER])
        self.assertTrue(groupes["BRUNO"][0]["adresse"])
        self.assertFalse(groupes["ANNA"][0]["adresse"])

    def test_preparateurs(self):
        lignes = m.lignes_preparateurs(m.lire_manquants(self._fichier()))
        self.assertEqual(lignes, [
            ["Préparateur", "Qté manquante", "CA"],
            ["PREP DEUX", "2", "12,00"],  # casse unifiée ; 1×2 + 1×10
            ["PREP UN", "5", "14,00"],    # 2×2 + 2×5 (cookie sans prix)
        ])

    def test_csv_excel(self):
        chemin = tempfile.NamedTemporaryFile(suffix=".csv", delete=False).name
        self.addCleanup(os.unlink, chemin)
        m.ecrire_csv([["a", "b"], ["1", "2,5"]], chemin)
        with open(chemin, "rb") as f:
            self.assertEqual(f.read(), b"\xef\xbb\xbfa;b\r\n1;2,5\r\n")

    def test_contenance(self):
        self.assertAlmostEqual(m.contenance_libelle("Kinder t9x2 soit 423g"), 0.423)
        self.assertAlmostEqual(m.contenance_libelle("Dove 4x90g"), 0.36)
        self.assertAlmostEqual(m.contenance_libelle("Tipiak 6x90g 540g"), 0.54)
        self.assertAlmostEqual(m.contenance_libelle("Rians - 2 pots de 100g"), 0.2)
        self.assertAlmostEqual(m.contenance_libelle("Crémant 75cl"), 0.75)
        self.assertIsNone(m.contenance_libelle("Cookie x3"))

    def test_prix_a_la_piece(self):
        ligne = lambda lib, prix: {"prix": prix, "libelle": lib, "poids": None, "a_collecter": 1}
        self.assertAlmostEqual(m.prix_unitaire(ligne("Serviettes NANA, x12", "€0.17")), 2.04)
        self.assertAlmostEqual(m.prix_unitaire(ligne("Lingettes 2x22", "€0.15")), 6.6)
        self.assertAlmostEqual(m.prix_unitaire(ligne("Papier cadeau 1x10m 70g", "€3.49")), 3.49)
        self.assertAlmostEqual(m.prix_unitaire(ligne("Mascara noir", "€12.50")), 12.5)

    def test_prix_du_substituant(self):
        base = {"poids": None, "type": "Substitution", "preparateur": "P",
                "a_collecter": 1, "collectee": 0, "ean_subst": "", "libelle_subst": "",
                "prix_subst": None}
        lignes = [dict(base, ean="1", libelle="FRUITY PANDI", prix="€10.45/kg",
                       ean_subst="2", libelle_subst="FRUITY PANDI", prix_subst=2.09)]
        self.assertAlmostEqual(m.regrouper(lignes)["1"]["prix"], 2.09)

    def test_choisir_source(self):
        fichiers = [
            {"name": "substitutions_shortages_list_20261211.csv", "modifiedTime": "2026-12-11T16:00:00Z"},
            {"name": "manquants_20261211.pdf", "modifiedTime": "2026-12-11T16:05:00Z"},
            {"name": "substitutions_shortages_list_20261212.xlsx", "modifiedTime": "2026-12-12T16:00:00Z"},
        ]
        self.assertEqual(m.choisir_source(fichiers)["name"],
                         "substitutions_shortages_list_20261212.xlsx")
        self.assertIsNone(m.choisir_source(fichiers[1:2]))

    def test_attendre_source(self):
        fichier = {"name": "substitutions_shortages_list_20261230.csv", "modifiedTime": "2026-12-30T16:53:26Z"}
        with mock.patch.object(m, "PAUSE_SOURCE_S", 0):
            # Fichier arrivé après le lancement.
            lister = mock.Mock(side_effect=[[], [], [fichier]])
            self.assertEqual(m.attendre_source(lister), fichier)
            self.assertEqual(lister.call_count, 3)
            with mock.patch.object(m, "ATTENTE_SOURCE_S", 0):
                self.assertIsNone(m.attendre_source(lambda: []))

    def test_produit_inconnu_hygiene_en_dph(self):
        inconnu = lambda e: m.SANS_RAYON
        self.assertEqual(m.rayon_produit(inconnu, "1", "Shampooing ULTRA DOUX Camomille 600ml"), "J")
        self.assertEqual(m.rayon_produit(inconnu, "1", "Cookie x3"), m.SANS_RAYON)
        self.assertEqual(m.rayon_produit(lambda e: "L", "1", "Shampooing"), "L")

    def test_pdf(self):
        sortie = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False).name
        self.addCleanup(os.unlink, sortie)
        m.generer_pdf(self._groupes(), "Manquants", sortie)
        self.assertGreater(os.path.getsize(sortie), 1000)
        m.generer_pdf({}, "Manquants", sortie)
        self.assertGreater(os.path.getsize(sortie), 1000)


if __name__ == "__main__":
    unittest.main()
