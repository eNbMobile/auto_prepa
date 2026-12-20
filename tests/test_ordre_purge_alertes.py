"""La purge des alertes anticipation en attente passe apres le traitement des
nouvelles commandes (elle ne retarde plus le bon), et reste faite sans
nouvelle commande."""
import os
import sys
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import auto_prepa as ap


def _lancer(nouveaux):
    ordre = []
    with mock.patch.object(ap, "telecharger_bons_email", lambda *a: dict(nouveaux)), \
            mock.patch.object(ap, "_purger_alertes_anticipation_en_attente",
                              lambda d, g, nums=(): ordre.append(("purge", sorted(nums)))), \
            mock.patch.object(ap, "traiter_commande_pdf",
                              lambda d, g, s, pdf, *a: ordre.append(("traite", pdf))
                              or ("processed", None, None, False)), \
            mock.patch.object(ap, "BDC_DIR", "/tmp/bdc_test_ordre"):
        ap._traiter_nouvelles_commandes(None, None, None, "10h00", None, None, False)
    return ordre


def test_purge_apres_les_commandes():
    ordre = _lancer({"BonDeCommande_1.pdf": ("21_12", "12_2026")})
    assert ordre == [("traite", "BonDeCommande_1.pdf"), ("purge", ["1"])]


def test_purge_sans_nouvelle_commande():
    assert _lancer({}) == [("purge", [])]


def test_registre_drive_non_relu_a_la_reception():
    """Seules les annulations traitees dans ce run sont ecartees."""
    ordre = []
    with mock.patch.object(ap, "commandes_annulees",
                           lambda d: (_ for _ in ()).throw(AssertionError("registre lu"))), \
            mock.patch.object(ap, "_ANNULEES_CE_RUN", {"1"}), \
            mock.patch.object(ap, "_purger_alertes_anticipation_en_attente", lambda *a: None), \
            mock.patch.object(ap, "traiter_commande_pdf",
                              lambda d, g, s, pdf, *a: ordre.append(pdf)
                              or ("processed", None, None, False)), \
            mock.patch.object(ap, "BDC_DIR", "/tmp/bdc_test_ordre"):
        ap._traiter_nouvelles_commandes(
            None, None, None, "10h00", None, None, False,
            nouveaux={"BonDeCommande_1.pdf": ("21_12", "12_2026"),
                      "BonDeCommande_2.pdf": ("21_12", "12_2026")})
    assert ordre == ["BonDeCommande_2.pdf"]
