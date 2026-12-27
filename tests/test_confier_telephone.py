import json
import re

import confier_telephone


def _confier(monkeypatch, tmp_path, etats):
    sortie = tmp_path / "sortie"
    monkeypatch.setenv("GITHUB_OUTPUT", str(sortie))
    monkeypatch.setenv("INPUTS", json.dumps({"secours": False}))
    monkeypatch.setenv("DEMANDE", "9-1")
    monkeypatch.setattr(confier_telephone.sys, "argv", ["x", "manquants"])
    monkeypatch.setattr(confier_telephone, "PAUSE_S", 0)
    appels = []
    monkeypatch.setattr(confier_telephone, "proposer",
                        lambda *a: appels.append(a) or etats[len(appels) - 1])
    confier_telephone.main()
    assert all(a == appels[0] for a in appels)
    return re.search(r"pris=(\d)", sortie.read_text()).group(1), len(appels)


def test_confier_au_telephone(monkeypatch, tmp_path):
    for etats, attendu in ((["accepte"], ("1", 1)), (["refuse"], ("0", 1)),
                           (["incertain", "accepte"], ("1", 2)), (["absent"] * 3, ("0", 3)),
                           (["incertain"] + ["absent"] * 7, ("0", 8)),
                           (["absent, relais suspendu"] * 3, ("1", 3)),
                           (["absent, relais suspendu", "accepte"], ("1", 2)),
                           (["incertain, relais suspendu"] * 8, ("1", 8))):
        dossier = tmp_path / str(len(etats)) / (etats[0] + etats[-1])
        dossier.mkdir(parents=True)
        assert _confier(monkeypatch, dossier, etats) == attendu


def test_jeton_jamais_affiche(monkeypatch):
    monkeypatch.setenv("JETON", "secret")
    monkeypatch.setattr(confier_telephone, "URL_WORKER", "http://127.0.0.1:9")
    assert "secret" not in confier_telephone.proposer("manquants", {}, "1")
