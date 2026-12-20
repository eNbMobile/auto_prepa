import fcntl
import threading
import time
from concurrent.futures import Future

import auto_prepa as ap


def _raz(monkeypatch):
    monkeypatch.setattr(ap, "_LIBERE", False)
    monkeypatch.setattr(ap, "_MARQUAGE", None)
    monkeypatch.setattr(ap, "_BONS_RESTANTS", None)
    monkeypatch.setattr(ap, "_VERROU_SUIVI", None)


def test_relais_libere_apres_le_dernier_bon_et_le_marquage(monkeypatch, capsys):
    _raz(monkeypatch)
    monkeypatch.delenv("PREPA_VERROU_SUIVI", raising=False)
    marquage = Future()
    monkeypatch.setattr(ap, "_MARQUAGE", marquage)
    monkeypatch.setattr(ap, "_BONS_RESTANTS", 2)
    ap._apres_depot_bon()
    assert ap.MARQUE_LIBERE not in capsys.readouterr().out
    threading.Timer(0.3, marquage.set_result, [None]).start()
    debut = time.time()
    ap._apres_depot_bon()
    assert time.time() - debut >= 0.25        # attend la libellisation
    assert capsys.readouterr().out.count(ap.MARQUE_LIBERE) == 1
    ap._liberer_relais()
    assert ap.MARQUE_LIBERE not in capsys.readouterr().out


def test_suivi_attend_celui_du_run_precedent(monkeypatch, tmp_path):
    _raz(monkeypatch)
    chemin = tmp_path / "suivi.lock"
    monkeypatch.setenv("PREPA_VERROU_SUIVI", str(chemin))
    precedent = open(chemin, "a")
    fcntl.flock(precedent, fcntl.LOCK_EX)
    pris = threading.Event()
    t = threading.Thread(target=lambda: (ap._prendre_verrou_suivi(), pris.set()))
    t.start()
    assert not pris.wait(0.3)
    fcntl.flock(precedent, fcntl.LOCK_UN)
    precedent.close()
    assert pris.wait(5)
    t.join()
    ap._VERROU_SUIVI.close()
