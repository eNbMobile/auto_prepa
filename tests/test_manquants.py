import os
import sys
import tempfile
import unittest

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
RAYONS = {"3000000000017": "L", "3000000000024": "J", "2000000000008": "P",
          "3000000000048": m.SANS_RAYON}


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
        self.assertTrue(b["promo"])
        self.assertEqual(b["qte"], 2)
        self.assertEqual(b["libelle"], "Produit B Natur'&Oui 85g")
        self.assertAlmostEqual(produits["2000000000008"]["prix"], 10.0)
        self.assertNotIn("3000000000031", produits)  # tout collecté
        self.assertIsNone(produits["3000000000048"]["prix"])

    def test_rayons_eldph_seulement(self):
        produits = m.regrouper(m.lire_manquants(self._fichier()))
        rayons = m.par_rayon(produits, RAYONS.get)
        # Ordre ELDPH (épicerie sucrée, salée, liquides, DPH) puis rayon inconnu ;
        # la boucherie (P) n'apparaît pas.
        self.assertEqual(list(rayons), ["L", "J", m.SANS_RAYON])
        self.assertEqual(m.nom_rayon("L"), "Épicerie sucrée")
        self.assertNotIn("L", m.nom_rayon("J"))

    def test_preparateurs(self):
        lignes = m.lignes_preparateurs(m.lire_manquants(self._fichier()), RAYONS.get)
        totaux = {l[0]: l for l in lignes if l[1] == "TOTAL"}
        self.assertEqual(set(totaux), {"PREP UN", "PREP DEUX"})  # casse unifiée
        self.assertEqual(totaux["PREP UN"][5], "5")       # 2 + 2 + 1
        self.assertEqual(totaux["PREP UN"][7], "14,00")    # 2×2 + 2×5 (cookie sans prix)
        self.assertEqual(totaux["PREP DEUX"][5], "2")
        self.assertEqual(totaux["PREP DEUX"][7], "12,00")  # 1×2 + 1×10
        self.assertEqual(lignes[0][0], "Préparateur")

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

    def test_choisir_source(self):
        fichiers = [
            {"name": "substitutions_shortages_list_20261211.csv", "modifiedTime": "2026-12-11T16:00:00Z"},
            {"name": "manquants_20261211.pdf", "modifiedTime": "2026-12-11T16:05:00Z"},
            {"name": "substitutions_shortages_list_20261212.xlsx", "modifiedTime": "2026-12-12T16:00:00Z"},
        ]
        self.assertEqual(m.choisir_source(fichiers)["name"],
                         "substitutions_shortages_list_20261212.xlsx")
        self.assertIsNone(m.choisir_source(fichiers[1:2]))

    def test_produit_inconnu_hygiene_en_dph(self):
        inconnu = lambda e: m.SANS_RAYON
        self.assertEqual(m.rayon_produit(inconnu, "1", "Shampooing ULTRA DOUX Camomille 600ml"), "J")
        self.assertEqual(m.rayon_produit(inconnu, "1", "Cookie x3"), m.SANS_RAYON)
        self.assertEqual(m.rayon_produit(lambda e: "L", "1", "Shampooing"), "L")

    def test_pdf(self):
        produits = m.regrouper(m.lire_manquants(self._fichier()))
        sortie = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False).name
        self.addCleanup(os.unlink, sortie)
        m.generer_pdf(m.par_rayon(produits, lambda e: "M"), "Manquants", sortie)
        self.assertGreater(os.path.getsize(sortie), 1000)


if __name__ == "__main__":
    unittest.main()
