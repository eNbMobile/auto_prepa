"""Surveillance de la batterie du téléphone."""
import json
import time

import pytest

import alerte_batterie as ab
import relais_telephone as rt


def mesure(niveau=85, branche=True, temperature=30.0, surchauffe=False):
    return {"niveau": niveau, "branche": branche, "temperature": temperature, "surchauffe": surchauffe}


def _commande(tmp_path, monkeypatch, script):
    f = tmp_path / "termux-battery-status"
    f.write_text("#!/bin/sh\n" + script)
    f.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")


@pytest.mark.parametrize("brut, attendu", [
    # Batterie protégée à 85 % : branché sans charger.
    ({"plugged": "PLUGGED_AC", "status": "NOT_CHARGING", "health": "GOOD", "percentage": 85,
      "temperature": 28.4}, mesure(85, True, 28.4)),
    ({"plugged": "UNPLUGGED", "health": "OVERHEAT", "level": 40, "scale": 80, "temperature": 50},
     mesure(50, False, 50.0, True)),
    ({"error": "x"}, None), ([], None)])
def test_lire(tmp_path, monkeypatch, brut, attendu):
    _commande(tmp_path, monkeypatch, f"echo '{json.dumps(brut)}'\n")
    assert ab.lire() == attendu


def test_lire_commande_absente_ou_bloquee(tmp_path, monkeypatch):
    with monkeypatch.context() as m:
        m.setenv("PATH", str(tmp_path))
        assert ab.lire() is None
    # Un processus fils garde la sortie ouverte : le délai doit tenir quand même.
    _commande(tmp_path, monkeypatch, "sleep 30\necho fin\n")
    monkeypatch.setattr(ab, "DELAI_LECTURE_S", 0.3)
    debut = time.time()
    assert ab.lire() is None
    assert time.time() - debut < 5


@pytest.fixture
def relais(tmp_path, monkeypatch):
    class R:
        mails, envoi_ok = [], True
        suivi = ab.Suivi(str(tmp_path / "batterie.json"))

        def lire(self, m, fois=1):
            monkeypatch.setattr(ab, "lire", lambda: m)
            avant = len(self.mails)
            for _ in range(fois):
                rt.verifier_batterie(self.suivi)
            return self.mails[avant:]

        def redemarrer(self):
            self.suivi = ab.Suivi(str(tmp_path / "batterie.json"))
    r = R()
    r.mails = []
    monkeypatch.setattr(rt, "envoyer_mail_batterie",
                        lambda sujet, texte: (r.mails.append(sujet), r.envoi_ok)[1])
    return r


def test_debranche_un_seul_mail_par_incident(relais):
    assert relais.lire(mesure(), 5) == []
    assert relais.lire(mesure(branche=False)) == []        # bref : ignoré
    assert relais.lire(mesure()) == []
    assert len(relais.lire(mesure(branche=False), 5)) == 1
    relais.redemarrer()
    assert relais.lire(mesure(branche=False), 5) == []
    relais.lire(mesure())
    assert len(relais.lire(mesure(branche=False), 2)) == 1


def test_niveaux_et_temperature(relais):
    assert "30 %" in relais.lire(mesure(30), 3)[0]
    assert relais.lire(mesure(35), 2) + relais.lire(mesure(29), 3) == []   # autour du seuil
    assert "15 %" in relais.lire(mesure(12), 3)[0]
    relais.lire(mesure(80))
    assert len(relais.lire(mesure(30), 3)) == 1
    relais.lire(mesure())
    assert "chaude" in relais.lire(mesure(temperature=45), 3)[0]
    assert relais.lire(mesure(temperature=43)) + relais.lire(mesure(temperature=46), 3) == []


def test_illisible_puis_retour(relais):
    relais.lire(mesure(branche=False), 2)
    assert relais.lire(None, 2) == []
    assert relais.lire(None, 3) == ["Batterie du téléphone : surveillance impossible"]
    assert relais.lire(mesure(branche=False), 3) == []     # déjà annoncé avant


def test_mail_en_echec_reessaye(relais):
    relais.envoi_ok = False
    assert len(relais.lire(mesure(branche=False), 3)) == 2
    relais.envoi_ok = True
    assert len(relais.lire(mesure(branche=False), 3)) == 1


def test_envoi_par_un_processus_isole(tmp_path, monkeypatch):
    code = tmp_path / "code"
    code.mkdir()
    (code / "bootstrap.py").write_text(
        "import os, sys\n"
        "assert sys.argv[1] == 'alerte_batterie.py' and 'GH_PAT' not in os.environ\n"
        "print('raison'); sys.exit(0 if os.environ['SUJET'] == 'ok' else 1)\n")
    notes = []
    monkeypatch.setenv("GH_PAT", "x")
    monkeypatch.setattr(rt, "ICI", str(code))
    monkeypatch.setattr(rt, "DOSSIER_ETAT", str(tmp_path))
    monkeypatch.setattr(rt, "journal", notes.append)
    assert rt.envoyer_mail_batterie("ok", "t") and notes == []
    assert not rt.envoyer_mail_batterie("ko", "t") and "raison" in notes[0]
    assert [p.name for p in tmp_path.iterdir()] == ["code"]
