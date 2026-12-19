import json
import queue
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import relais_telephone as rt


def test_jeton_valide():
    assert rt.jeton_valide("Bearer abc", "abc")
    assert not rt.jeton_valide("Bearer abd", "abc")
    assert not rt.jeton_valide("abc", "abc")
    assert not rt.jeton_valide(None, "abc")
    assert not rt.jeton_valide("Bearer ", "")


def _serveur(monkeypatch):
    monkeypatch.setenv("TELEPHONE_TOKEN", "secret")
    file_runs = queue.Queue()
    serveur = ThreadingHTTPServer(("127.0.0.1", 0), rt.creer_gestionnaire(file_runs))
    threading.Thread(target=serveur.serve_forever, daemon=True).start()
    return serveur, file_runs


def _lancer(port, jeton, corps):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/lancer", data=json.dumps(corps).encode(),
        headers={"Authorization": f"Bearer {jeton}"})
    try:
        return urllib.request.urlopen(req, timeout=5).status
    except urllib.error.HTTPError as e:
        return e.code


def test_lancer_refuse_sans_bon_jeton(monkeypatch):
    serveur, file_runs = _serveur(monkeypatch)
    try:
        assert _lancer(serveur.server_port, "mauvais", {"source": "gmail"}) == 403
        assert file_runs.empty()
    finally:
        serveur.shutdown()


def test_lancer_accepte_et_ne_cumule_pas(monkeypatch):
    serveur, file_runs = _serveur(monkeypatch)
    try:
        assert _lancer(serveur.server_port, "secret", {"source": "gmail"}) == 202
        assert _lancer(serveur.server_port, "secret", {"source": "gmail-relance"}) == 202
        assert file_runs.qsize() == 1
        assert file_runs.get()["source"] == "gmail"
    finally:
        serveur.shutdown()


def test_echec_relance_sur_github(monkeypatch, tmp_path):
    appels = []
    monkeypatch.setattr(rt, "DOSSIER_CACHE", str(tmp_path / "cache"))
    monkeypatch.setattr(rt, "DOSSIER_LOGS", str(tmp_path / "logs"))
    monkeypatch.setattr(rt, "mettre_a_jour_code", lambda: None)
    monkeypatch.setattr(rt, "signaler_fin", lambda: appels.append("termine"))
    monkeypatch.setattr(rt, "relancer_sur_github", lambda raison: appels.append("github"))

    class Resultat:
        def __init__(self, code):
            self.returncode = code

    monkeypatch.setattr(rt.subprocess, "run", lambda *a, **k: Resultat(1))
    rt.executer_run({"source": "gmail"})
    monkeypatch.setattr(rt.subprocess, "run", lambda *a, **k: Resultat(0))
    rt.executer_run({"source": "gmail"})
    assert appels == ["github", "termine"]


def test_secours_passe_par_le_worker_puis_direct(monkeypatch):
    import urllib.error

    class Rep:
        status = 204

    appels = []

    def faux_post(url, corps, entetes=None, timeout=15):
        appels.append("worker" if "/secours" in url else "github")
        if etat[appels[-1]] == "ko":
            raise urllib.error.HTTPError(url, 403, "refus", {}, None)
        return Rep()

    monkeypatch.setattr(rt, "_post", faux_post)
    monkeypatch.setattr(rt, "signaler_fin", lambda: appels.append("termine"))

    etat = {"worker": "ok", "github": "ok"}
    assert rt.relancer_sur_github("x") and appels == ["worker"]

    appels.clear(); etat = {"worker": "ko", "github": "ok"}
    assert rt.relancer_sur_github("x") and appels == ["worker", "github"]

    appels.clear(); etat = {"worker": "ko", "github": "ko"}
    assert not rt.relancer_sur_github("x") and appels == ["worker", "github", "termine"]
