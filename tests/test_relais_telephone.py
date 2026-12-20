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

    monkeypatch.setattr(rt, "lancer_horodate", lambda *a, **k: 1)
    rt.executer_run({"source": "gmail"})
    monkeypatch.setattr(rt, "lancer_horodate", lambda *a, **k: 0)
    rt.executer_run({"source": "gmail"})
    assert appels == ["github", "termine"]


def test_sortie_horodatee(tmp_path):
    import io
    import sys
    import time
    log = io.StringIO()
    code = rt.lancer_horodate([sys.executable, "-c", "print('a'); print('b')"],
                              log, time.time(), 30)
    lignes = log.getvalue().splitlines()
    assert code == 0
    assert [l.split("s ", 1)[1] for l in lignes] == ["a", "b"]


def test_sortie_horodatee_timeout(tmp_path):
    import io
    import sys
    import time
    code = rt.lancer_horodate([sys.executable, "-c", "import time; time.sleep(5)"],
                              io.StringIO(), time.time(), 0.5)
    assert code == "timeout"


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


def test_aut_prep_confie_l_anticipation_au_telephone(monkeypatch, tmp_path):
    import auto_prepa as ap
    monkeypatch.setenv("ANTICIPATION_LOCALE", str(tmp_path))
    monkeypatch.setattr(ap.urllib.request, "urlopen",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("pas de GitHub")))
    ap.declencher_assemblage_anticipation("123", "21_12", "12_2026", regenerer=True)
    ap.declencher_retrait_anticipation("456", "21_12", "12_2026")
    fichiers = sorted(p for p in tmp_path.iterdir())
    assert [p.suffix for p in fichiers] == [".json", ".json"]
    demandes = [json.loads(p.read_text()) for p in fichiers]
    assert demandes[0] == {"event_type": "anticipation_assemble", "client_payload": {
        "numero": "123", "dossier_jj_mm": "21_12", "dossier_mm_aaaa": "12_2026", "regenerer": True}}
    assert demandes[1]["event_type"] == "anticipation_retirer"


def _demande_anticipation(tmp_path, monkeypatch):
    monkeypatch.setattr(rt, "DOSSIER_LOGS", str(tmp_path / "logs"))
    chemin = tmp_path / "1_anticipation_assemble.json"
    chemin.write_text(json.dumps({"event_type": "anticipation_assemble", "client_payload": {
        "numero": "123", "dossier_jj_mm": "21_12", "dossier_mm_aaaa": "12_2026", "regenerer": True}}))
    return chemin


class _Resultat:
    def __init__(self, code):
        self.returncode = code


def test_anticipation_executee_sur_le_telephone(monkeypatch, tmp_path):
    chemin = _demande_anticipation(tmp_path, monkeypatch)
    lances, dispatches = [], []
    monkeypatch.setattr(rt.subprocess, "run", lambda cmd, **k: lances.append(cmd) or _Resultat(0))
    monkeypatch.setattr(rt, "dispatch_github", dispatches.append)
    rt.executer_anticipation(str(chemin))
    assert lances[0][1].endswith("assembler_anticipation.py")
    assert lances[0][2:] == ["--numero", "123", "--jour", "21_12", "--mois", "12_2026", "--regenerer"]
    assert dispatches == [] and not chemin.exists()


def test_anticipation_en_echec_repassee_a_github(monkeypatch, tmp_path):
    chemin = _demande_anticipation(tmp_path, monkeypatch)
    dispatches = []
    monkeypatch.setattr(rt.subprocess, "run", lambda cmd, **k: _Resultat(1))
    monkeypatch.setattr(rt, "dispatch_github", dispatches.append)
    rt.executer_anticipation(str(chemin))
    assert dispatches[0]["event_type"] == "anticipation_assemble"
    assert not chemin.exists()
