"""Debut de run : seul le mail de commande est sur le chemin du bon ; mails
de modification traites apres les nouvelles commandes, confirmations
libellisees seulement si la config permet de generer les bons ; ni config
reverifiee, ni registre des annulations."""
import pytest

import auto_prepa as ap


def _lancer(monkeypatch, modifications, manquants=(), ordre=None, creds=None):
    ordre = [] if ordre is None else ordre
    monkeypatch.setattr(ap, "_CREDS", None)
    monkeypatch.setattr(ap, "build", lambda *a, **k: object())
    monkeypatch.setattr(ap, "_preparer_run", lambda: ordre.append("preparation") or "creds")
    monkeypatch.setattr(ap, "commandes_annulees",
                        lambda d: (_ for _ in ()).throw(AssertionError("registre lu")))
    monkeypatch.setattr(ap, "_empreintes_config_drive",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("config relue")))

    def confirmations(g, cache, a_marquer):
        a_marquer.append("mail1")
        return {"BonDeCommande_1.pdf": ("21_12", "12_2026")}
    monkeypatch.setattr(ap, "telecharger_bons_email", confirmations)
    monkeypatch.setattr(ap, "traiter_modifications_clients",
                        lambda *a, messages=None: ordre.append("modifs") or (None, None, False))
    monkeypatch.setattr(ap, "config_manquante", lambda: list(manquants))
    monkeypatch.setattr(ap, "_rattrapages_livraison", lambda *a: None)
    monkeypatch.setattr(ap, "_marquer_confirmations", lambda g, ids: ordre.append(("marque", ids)))
    monkeypatch.setattr(ap, "_traiter_nouvelles_commandes",
                        lambda *a, nouveaux=None: ordre.append(("commandes", nouveaux)) or (None, None, False))
    ap._main(creds)
    return ordre


def test_sans_modification(monkeypatch):
    ordre = _lancer(monkeypatch, [])
    assert ("commandes", {"BonDeCommande_1.pdf": ("21_12", "12_2026")}) in ordre
    assert ("marque", ["mail1"]) in ordre


def test_prechauffe_ne_refait_pas_la_preparation(monkeypatch):
    assert "preparation" not in _lancer(monkeypatch, [], creds="creds")


def test_modifications_apres_les_commandes(monkeypatch):
    ordre = _lancer(monkeypatch, [])
    noms = [e if isinstance(e, str) else e[0] for e in ordre]
    assert noms.index("commandes") < noms.index("modifs")


def test_config_manquante_emails_non_libellises(monkeypatch):
    ordre = []
    with pytest.raises(SystemExit):
        _lancer(monkeypatch, [], manquants=["gencod_adresses.csv"], ordre=ordre)
    # modifications traitees quand meme ; rien de libellise ni de commande traitee
    assert ordre == ["preparation", "modifs"]


def test_relais_libere_entre_les_commandes_et_les_modifications(monkeypatch):
    monkeypatch.setattr(ap, "_LIBERE", False)
    monkeypatch.setattr(ap, "_MARQUAGE", None)
    monkeypatch.setattr(ap, "_VERROU_SUIVI", None)
    monkeypatch.delenv("PREPA_VERROU_SUIVI", raising=False)
    ordre = []
    monkeypatch.setattr(ap, "_prendre_verrou_suivi", lambda: ordre.append("verrou"))
    _lancer(monkeypatch, [], ordre=ordre)
    noms = [e if isinstance(e, str) else e[0] for e in ordre]
    assert ap._LIBERE
    assert noms.index("marque") < noms.index("verrou")
    assert noms.index("commandes") < noms.index("verrou") < noms.index("modifs")
