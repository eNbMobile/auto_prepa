"""Debut de run : lectures faites en parallele de Gmail, modifications
traitees avant les nouvelles commandes, confirmations libellisees seulement
si la config permet de generer les bons."""
import pytest

import auto_prepa as ap


def _lancer(monkeypatch, modifications, manquants=(), ordre=None):
    ordre = [] if ordre is None else ordre
    monkeypatch.setattr(ap, "_CREDS", None)
    monkeypatch.setattr(ap, "build", lambda *a, **k: object())
    monkeypatch.setattr(ap, "_preparer_run", lambda: "creds")
    monkeypatch.setattr(ap, "_lister_modifications", lambda g: list(modifications))
    monkeypatch.setattr(ap, "telecharger_bons_traitement_manuel", lambda d, c: ({}, {}))
    monkeypatch.setattr(ap, "commandes_annulees", lambda d: {"9"})

    def confirmations(g, cache, a_marquer):
        a_marquer.append("mail1")
        return {"BonDeCommande_1.pdf": ("21_12", "12_2026")}
    monkeypatch.setattr(ap, "telecharger_bons_email", confirmations)
    monkeypatch.setattr(ap, "traiter_modifications_clients",
                        lambda *a, messages=None: ordre.append(("modifs", messages)) or (None, None, False))
    monkeypatch.setattr(ap, "config_manquante", lambda: list(manquants))
    monkeypatch.setattr(ap, "_rattrapages_livraison", lambda *a: None)
    monkeypatch.setattr(ap, "_marquer_confirmations", lambda g, ids: ordre.append(("marque", ids)))
    monkeypatch.setattr(ap, "_traiter_nouvelles_commandes",
                        lambda *a, recuperes=None: ordre.append(("commandes", recuperes)) or (None, None, False))
    ap._main()
    return ordre


def test_sans_modification(monkeypatch):
    ordre = _lancer(monkeypatch, [])
    commandes = [e for e in ordre if e[0] == "commandes"][0][1]
    assert commandes[0] == {"BonDeCommande_1.pdf": ("21_12", "12_2026")}
    assert commandes[2] == {"9"}
    assert ("marque", ["mail1"]) in ordre


def test_modifications_avant_les_commandes_et_registre_relu(monkeypatch):
    ordre = _lancer(monkeypatch, [{"id": "m"}])
    noms = [e[0] for e in ordre]
    assert noms.index("modifs") < noms.index("commandes")
    assert ordre[noms.index("modifs")][1] == [{"id": "m"}]
    assert ordre[noms.index("commandes")][1][2] is None


def test_config_manquante_emails_non_libellises(monkeypatch):
    ordre = []
    with pytest.raises(SystemExit):
        _lancer(monkeypatch, [], manquants=["gencod_adresses.csv"], ordre=ordre)
    assert ordre == []  # rien de libellise ni de traite


def test_lectures_simultanees(monkeypatch):
    """Les quatre lectures tournent en meme temps, pas l'une apres l'autre."""
    import threading
    barriere = threading.Barrier(4, timeout=5)

    def attendre(valeur):
        def f(*a, **k):
            barriere.wait()
            return valeur
        return f
    monkeypatch.setattr(ap, "_CREDS", None)
    monkeypatch.setattr(ap, "_lister_modifications", attendre([]))
    monkeypatch.setattr(ap, "telecharger_bons_traitement_manuel", attendre(({}, {})))
    monkeypatch.setattr(ap, "commandes_annulees", attendre(set()))
    monkeypatch.setattr(ap, "_empreintes_config_drive", attendre({"a": "1"}))
    lu = ap._lectures_paralleles(None, None, True)
    assert lu == {"modifications": [], "manuels": ({}, {}), "annulees": set(),
                  "empreintes": {"a": "1"}}
