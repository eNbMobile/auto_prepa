import json
import queue
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

import relais_telephone as rt


@pytest.fixture(autouse=True)
def _sans_prechauffage(monkeypatch):
    # Jamais de vrai aut_prep lancé en arrière-plan pendant les tests.
    monkeypatch.setenv("RELAIS_PRECHAUFFE", "0")
    monkeypatch.setattr(rt, "PRECHAUFFE", None)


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


FAUX_AUT_PREP = """
import sys
print("[jalon] demarrage auto_prepa")
print("[jalon] prechargement pret", flush=True)
if not sys.stdin.readline().strip():
    sys.exit(0)
print("[jalon] depart")
print("commande traitee")
sys.exit(int(sys.argv[1]) if len(sys.argv) > 1 else 0)
"""


def _faux_prechauffe(monkeypatch, tmp_path, contenu=FAUX_AUT_PREP):
    (tmp_path / "auto_prepa.py").write_text(contenu)
    monkeypatch.setattr(rt, "ICI", str(tmp_path))
    monkeypatch.setattr(rt, "DOSSIER_CACHE", str(tmp_path / "cache"))
    monkeypatch.setattr(rt, "DOSSIER_LOGS", str(tmp_path / "logs"))
    monkeypatch.setattr(rt, "mettre_a_jour_code", lambda: None)


def test_run_prechauffe_part_au_signal(monkeypatch, tmp_path):
    _faux_prechauffe(monkeypatch, tmp_path)
    appels = []
    monkeypatch.setattr(rt, "signaler_fin", lambda: appels.append("termine"))
    monkeypatch.setattr(rt, "relancer_sur_github", lambda r: appels.append("github"))
    monkeypatch.setattr(rt, "lancer_horodate",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("lancement normal")))
    pre = rt.Prechauffe()
    assert pre.attendre(20)
    rt.PRECHAUFFE = pre
    rt.executer_run({"source": "gmail"})
    assert appels == ["termine"]
    assert rt.PRECHAUFFE is None  # RELAIS_PRECHAUFFE=0 : pas de suivant
    journal = next((tmp_path / "logs").iterdir()).read_text()
    assert "(aut_prep préchauffé)" in journal
    assert journal.index("prechargement pret") < journal.index("depart") < journal.index("commande traitee")
    assert "fin (code 0)" in journal
    import os
    assert not os.path.exists(pre.work_dir)


def test_prechauffe_mort_repli_lancement_normal(monkeypatch, tmp_path):
    _faux_prechauffe(monkeypatch, tmp_path, "import sys; sys.exit(3)")
    lances = []
    monkeypatch.setattr(rt, "signaler_fin", lambda: None)
    monkeypatch.setattr(rt, "lancer_horodate", lambda *a, **k: lances.append(a[0]) or 0)
    rt.PRECHAUFFE = rt.Prechauffe()
    rt.executer_run({"source": "gmail"})
    assert len(lances) == 1 and lances[0][1].endswith("bootstrap.py")


def test_prechauffe_arrete_sans_signal(monkeypatch, tmp_path):
    _faux_prechauffe(monkeypatch, tmp_path)
    pre = rt.Prechauffe()
    assert pre.attendre(20)
    pre.proc.stdin.close()
    assert pre.proc.wait(timeout=10) == 0
    pre.arreter()


FAUX_AUT_PREP_SUIVI = """
import sys, time
print("[jalon] prechargement pret", flush=True)
if not sys.stdin.readline().strip():
    sys.exit(0)
print("bon depose")
print("[jalon] suivi en arriere-plan", flush=True)
time.sleep(1.5)
print("suivi termine")
sys.exit(int(sys.argv[1]) if len(sys.argv) > 1 else 0)
"""


def test_main_rendue_des_les_bons_deposes(monkeypatch, tmp_path):
    import time
    _faux_prechauffe(monkeypatch, tmp_path, FAUX_AUT_PREP_SUIVI)
    appels = []
    monkeypatch.setattr(rt, "signaler_fin", lambda: appels.append("termine"))
    monkeypatch.setattr(rt, "relancer_sur_github", lambda r: appels.append("github"))
    rt.PRECHAUFFE = rt.Prechauffe()
    assert rt.PRECHAUFFE.attendre(20)
    debut = time.time()
    rt.executer_run({"source": "gmail"})
    assert time.time() - debut < 1.2          # sans attendre le suivi
    assert appels == ["termine"]
    chemin = next((tmp_path / "logs").iterdir())
    assert "suivi termine" not in chemin.read_text()
    fin = time.time() + 10
    while "fin (code 0)" not in chemin.read_text() and time.time() < fin:
        time.sleep(0.1)
    time.sleep(0.2)
    assert "suivi termine" in chemin.read_text()
    assert appels == ["termine"]              # fin signalée une seule fois


def test_echec_du_suivi_relance_sur_github(monkeypatch, tmp_path):
    import time
    _faux_prechauffe(monkeypatch, tmp_path, FAUX_AUT_PREP_SUIVI.replace(
        "sys.exit(int(sys.argv[1]) if len(sys.argv) > 1 else 0)", "sys.exit(2)"))
    appels = []
    monkeypatch.setattr(rt, "signaler_fin", lambda: appels.append("termine"))
    monkeypatch.setattr(rt, "relancer_sur_github", lambda r: appels.append("github"))
    rt.PRECHAUFFE = rt.Prechauffe()
    assert rt.PRECHAUFFE.attendre(20)
    rt.executer_run({"source": "gmail"})
    fin = time.time() + 10
    while len(appels) < 2 and time.time() < fin:
        time.sleep(0.1)
    assert appels == ["termine", "github"]


def test_prechauffe_perime_renouvele(monkeypatch, tmp_path):
    _faux_prechauffe(monkeypatch, tmp_path)
    monkeypatch.setenv("RELAIS_PRECHAUFFE", "1")
    monkeypatch.setattr(rt, "_PROCHAIN_CONTROLE", 0.0)
    ancien = rt.Prechauffe()
    assert ancien.attendre(20)
    rt.PRECHAUFFE = ancien
    monkeypatch.setattr(rt, "DUREE_VIE_PRECHAUFFE_S", 0)
    rt.renouveler_prechauffe()
    nouveau = rt.PRECHAUFFE
    try:
        assert nouveau is not ancien and ancien.proc.poll() is not None
        rt.renouveler_prechauffe()            # contrôle espacé : rien de plus
        assert rt.PRECHAUFFE is nouveau
    finally:
        nouveau.arreter()
        rt.PRECHAUFFE = None


# ── Déplacer commandes ───────────────────────────────────────────────────────

INPUTS_DEPLACER = {"numeros": "111111 222222", "jour": "lendemain de la commande", "date": "",
                   "forcer": "true", "supprimer": "false"}


def _deplacement(monkeypatch, tmp_path, script):
    (tmp_path / "deplacer_commande.py").write_text(script)
    monkeypatch.setattr(rt, "ICI", str(tmp_path))
    monkeypatch.setattr(rt, "DOSSIER_LOGS", str(tmp_path / "logs"))
    monkeypatch.setattr(rt, "DOSSIER_DEPLACEMENTS", str(tmp_path / "file"))
    github = []
    monkeypatch.setattr(rt, "deplacement_sur_github", github.append)
    rt.deposer_deplacement(INPUTS_DEPLACER)
    chemin = next((tmp_path / "file").iterdir())
    rt.executer_deplacement(str(chemin))
    assert not chemin.exists()
    return github, next((tmp_path / "logs").glob("*-deplacement.log")).read_text()


def test_deplacement_execute_sur_le_telephone(monkeypatch, tmp_path):
    github, log = _deplacement(monkeypatch, tmp_path, "import sys; print(sys.argv[1:])")
    assert github == []
    assert ("['--numeros', '111111 222222', '--jour', 'lendemain de la commande', "
            "'--date', '', '--forcer']") in log


def test_deplacement_seules_les_commandes_en_erreur_vont_sur_github(monkeypatch, tmp_path):
    # Lignes au format exact de deplacer_commande.main().
    github, _ = _deplacement(monkeypatch, tmp_path, """
import sys
for ok, n in ((True, 111111), (False, 222222)):
    print(f"  {'OK ' if ok else 'ERREUR'} BonDeCommande_{n}.pdf : message")
sys.exit(1)
""")
    assert github == [{**INPUTS_DEPLACER, "numeros": "222222"}]


def test_deplacer_par_http(monkeypatch, tmp_path):
    monkeypatch.setattr(rt, "DOSSIER_DEPLACEMENTS", str(tmp_path))
    serveur, file_runs = _serveur(monkeypatch)

    def envoyer(jeton, corps):
        req = urllib.request.Request(
            f"http://127.0.0.1:{serveur.server_port}/deplacer", data=json.dumps(corps).encode(),
            headers={"Authorization": f"Bearer {jeton}"})
        try:
            return urllib.request.urlopen(req, timeout=5).status
        except urllib.error.HTTPError as e:
            return e.code

    try:
        assert envoyer("mauvais", INPUTS_DEPLACER) == 403
        assert envoyer("secret", {"numeros": ""}) == 400
        assert list(tmp_path.iterdir()) == []
        assert envoyer("secret", INPUTS_DEPLACER) == 202
        assert envoyer("secret", INPUTS_DEPLACER) == 202
        assert len(list(tmp_path.glob("*.json"))) == 2  # chaque demande compte
        assert file_runs.empty()
    finally:
        serveur.shutdown()
