"""Tâches du relais (routine du soir, nomenclature…) et journaux sur Drive."""
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
import queue

import pytest

import journal_runs
import redemarrage_relais
import relais_telephone as rt

ICI = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAUX = """
import os, sys
nom = os.path.basename(sys.argv[1] if sys.argv[0].endswith("bootstrap.py") else sys.argv[0])
print("lance", nom, sys.argv[2:] if sys.argv[0].endswith("bootstrap.py") else sys.argv[1:])
assert os.environ["HOME"] == os.getcwd() and "GH_PAT" not in os.environ
echecs = os.environ.get("ECHECS", "").split()
assert ("CONSOMMATION_R2_URL" in os.environ) == (nom == "alerte_r2.py")
assert ("URL_LISTE_VISUELS" in os.environ) == (nom == "collecte_ean.py")
if nom + ":mail" in echecs: print("  Email envoyé.")
if nom + ":anticipation" in echecs: print("  Email anticipation envoye.")
if nom + ":incident" in echecs: print("  Upload Archives/VMS/ échoué : x")
sys.exit(1 if nom in echecs else 0)
"""


@pytest.fixture
def env(monkeypatch, tmp_path):
    for nom in ("bootstrap.py", "deplacer_commandes_attente.py", "anticipation_commandes.py"):
        (tmp_path / nom).write_text(FAUX)
    (tmp_path / "jours_fermes.py").write_text("import os, sys; sys.exit(int(os.environ.get('FERME', 1)))")
    monkeypatch.setattr(rt, "ICI", str(tmp_path))
    monkeypatch.setattr(rt, "DOSSIER_LOGS", str(tmp_path / "logs"))
    monkeypatch.setattr(rt, "DOSSIER_TACHES", str(tmp_path / "taches"))
    monkeypatch.setattr(journal_runs, "DOSSIER_TAMPONS", str(tmp_path / "journaux"))
    monkeypatch.setattr(rt, "mettre_a_jour_code", lambda: None)
    monkeypatch.setattr(rt, "dependances_controle", lambda log: True)
    monkeypatch.setenv("GH_PAT", "x")
    monkeypatch.setattr(rt, "DOSSIER_VUES", str(tmp_path / "vues"))
    monkeypatch.setattr(rt, "_DERNIERE_REPRISE", {})
    github = []
    monkeypatch.setattr(rt, "workflow_sur_github",
                        lambda nom, voie, fichier, inputs: github.append((voie, fichier, inputs)) or True)
    return tmp_path, github


def _lancer(env, nom, demande=None, recue=None):
    tmp_path, github = env
    dossier = tmp_path / "taches" / nom
    rt.deposer_demande(str(dossier), {"inputs": rt.inputs_tache(nom, demande or {}),
                                      "recue": recue or time.time()})
    rt.executer_tache(nom, str(next(dossier.glob("*.json"))))
    assert list(dossier.iterdir()) == []
    logs = sorted((tmp_path / "logs").glob(f"*-{nom}.log")) if (tmp_path / "logs").exists() else []
    return re.findall(r"lance (\S+) (\[.*\])", logs[-1].read_text()) if logs else [], github


ROUTINE = ["deplacer_commandes_attente.py", "adresses_inconnues.py", "verif_lad.py",
           "generer_ventes.py", "difference_stocks.py", "alerte_r2.py"]


def test_routine_complete(env):
    lances, github = _lancer(env, "routine_soir")
    assert lances == [(n, "[]") for n in ROUTINE] and github == []


def test_routine_datee(env):
    lances, _ = _lancer(env, "routine_soir", {"date": "24/12/2026", "tester_alerte_r2": True})
    assert dict(lances) == {ROUTINE[0]: "[]", ROUTINE[2]: "[]", ROUTINE[5]: "['--tester']",
                            **{ROUTINE[i]: "['--date', '24/12/2026']" for i in (1, 3, 4)}}


def test_routine_jour_ferme_seulement_l_alerte_r2(env, monkeypatch):
    monkeypatch.setenv("FERME", "0")
    assert _lancer(env, "routine_soir")[0] == [("alerte_r2.py", "[]")]


@pytest.mark.parametrize("echecs, etapes", [
    ("verif_lad.py", "3"),
    ("deplacer_commandes_attente.py", "1,4"),       # ventes à refaire après le déplacement
    ("adresses_inconnues.py difference_stocks.py", "2,5"),
    ("difference_stocks.py difference_stocks.py:mail", None),   # mail parti : pas de second
    ("generer_ventes.py:incident", "4"),
    ("alerte_r2.py", "6"),                          # worker ou Cloudflare en panne
])
def test_routine_seules_les_etapes_en_echec_vont_sur_github(env, monkeypatch, echecs, etapes):
    monkeypatch.setenv("ECHECS", echecs)
    lances, github = _lancer(env, "routine_soir")
    assert len(lances) == 6
    attendu = [("/secours-tache/routine_soir", "routine_soir.yml",
                {"date": "", "tester_alerte_r2": "false", "etapes": etapes, "secours": "true"})]
    assert github == (attendu if etapes else [])


def test_demande_de_la_veille_ou_trop_ancienne(env, monkeypatch):
    hier = time.strftime("%d/%m/%Y", time.localtime(time.time() - 86400))
    monkeypatch.setattr(rt, "AGE_MAX_TACHE_S", {})
    lances, _ = _lancer(env, "routine_soir", recue=time.time() - 86400)
    assert ("generer_ventes.py", f"['--date', '{hier}']") in lances
    assert "verif_lad.py" not in dict(lances)
    assert _lancer(env, "cumul_ventes_semaine", recue=time.time() - 4 * 86400) == ([], [])


def test_jour_de_la_demande():
    import datetime
    def recue(*a):
        return datetime.datetime(*a).timestamp()
    cumul = {"date": ""}
    rt.fixer_jour("cumul_ventes_semaine", cumul, recue(2026, 7, 6, 0, 0, 5))   # lundi 0 h
    assert cumul == {"date": "05/07/2026"}
    calcul = {"dates": ""}
    assert rt.fixer_jour("calculer_stocks_insuffisants", calcul, recue(2026, 7, 6, 23, 59))
    assert calcul["dates"].split()[0] == "06/07/2026" and calcul["dates"].split()[-1] == "13/07/2026"


def test_coupure_apres_le_mail_pas_de_reprise(env):
    tmp_path, github = env
    dossier = tmp_path / "taches" / "calculer_stocks_insuffisants"
    dossier.mkdir(parents=True)
    (dossier / "1.json.a_repasser").write_text(json.dumps(
        {"inputs": {}, "recue": time.time(), "restantes": []}))
    rt.repasser_taches("calculer_stocks_insuffisants")
    assert github == [] and list(dossier.iterdir()) == []


def _reprise(env, contenu, nom="routine_soir"):
    tmp_path, github = env
    dossier = tmp_path / "taches" / nom
    dossier.mkdir(parents=True, exist_ok=True)
    (dossier / "1.json.a_repasser").write_text(json.dumps(contenu))
    rt.repasser_taches(nom)
    return github[-1][2] if github else None


def test_reprise_sans_etapes_connues_garde_les_etapes_demandees(env):
    assert _reprise(env, {"inputs": {"etapes": "2,5"}, "recue": time.time()})["etapes"] == "2,5"


def test_reprise_le_lendemain(env, monkeypatch):
    hier = time.time() - 86400
    monkeypatch.setattr(rt, "AGE_MAX_TACHE_S", {})
    # Livraisons du jour : jamais le lendemain, même avec une date saisie.
    monkeypatch.setattr(rt.jours_fermes, "est_ferme", lambda d: False)
    demande = {"inputs": {"date": "24/12/2026"}, "recue": hier, "restantes": ["3", "5"]}
    assert _reprise(env, demande)["etapes"] == "5"
    monkeypatch.setattr(rt, "_DERNIERE_REPRISE", {})
    monkeypatch.setattr(rt.jours_fermes, "est_ferme", lambda d: True)
    demande = {"inputs": {}, "recue": hier, "restantes": ["1", "4", "6"]}
    assert _reprise(env, demande)["etapes"] == "6"


def test_disque_plein_seules_les_etapes_en_echec_repassent(env, monkeypatch):
    monkeypatch.setenv("ECHECS", "difference_stocks.py")
    def plein(*a):
        raise OSError("disque plein")
    monkeypatch.setattr(rt, "_ecrire_demande", plein)
    _, github = _lancer(env, "routine_soir")
    assert [g[2]["etapes"] for g in github] == ["5"]


def test_coupure_apres_echec_du_deplacement_recalcule_les_ventes(env, monkeypatch):
    monkeypatch.setenv("ECHECS", "deplacer_commandes_attente.py")
    notes = []
    vrai = rt._ecrire_demande
    monkeypatch.setattr(rt, "_ecrire_demande", lambda c, d: notes.append(list(d["restantes"])) or vrai(c, d))
    _lancer(env, "routine_soir")
    assert ["1", "4", "5", "6"] in notes and ["1", "5", "6"] not in notes


def test_etape_orpheline_arretee(env):
    import subprocess
    import sys
    tmp_path, _ = env
    script = tmp_path / "bootstrap.py"
    script.write_text("import time; time.sleep(30)")
    proc = subprocess.Popen([sys.executable, str(script)], start_new_session=True)
    autre = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
    try:
        for p in (proc, autre):
            chemin = tmp_path / f"{p.pid}.en_cours"
            chemin.write_text(json.dumps({"pid": p.pid}))
            time.sleep(0.3)
            rt.arreter_orpheline(str(chemin))
        assert proc.wait(5) == -9 and autre.poll() is None
    finally:
        autre.kill()
        autre.wait()


def test_reprises_espacees(env):
    tmp_path, github = env
    dossier = tmp_path / "taches" / "manquants"
    dossier.mkdir(parents=True)
    for i in range(2):
        (dossier / f"{i}.json.a_repasser").write_text(json.dumps(
            {"inputs": {}, "recue": time.time(), "restantes": ["1"]}))
    rt.repasser_taches("manquants")
    rt.repasser_taches("manquants")
    assert len(github) == 1 and len(list(dossier.iterdir())) == 1


@pytest.mark.parametrize("nom, demande, attendu", [
    ("ajouter_nomenclature", {"gencod": "3250391234567", "code": "0" * 18},
     ("ajouter_nomenclature.py", f"['3250391234567', '{'0' * 18}']")),
    ("calculer_stocks_insuffisants", {"dates": "24/12/2026 25/12/2026", "j1": "", "seuil": "3"},
     ("calculer_stocks_insuffisants.py",
      "['--dates', '24/12/2026 25/12/2026', '--j1', 'j1.xlsx', '--seuil', '3']")),
    ("cumul_ventes_semaine", {"date": "20/12/2026"},
     ("cumul_ventes_semaine.py", "['--date', '20/12/2026']")),
    ("manquants", {"secours": False}, ("manquants.py", "[]")),
    ("collecte_ean", {}, ("collecte_ean.py", "[]")),
    ("anticipation_commandes", {"date": "28/12/2026"},
     ("anticipation_commandes.py", "['--date', '28/12/2026']")),
])
def test_taches_simples(env, monkeypatch, nom, demande, attendu):
    assert _lancer(env, nom, demande) == ([attendu], [])
    monkeypatch.setenv("ECHECS", attendu[0])
    _, github = _lancer(env, nom, demande)
    assert github[0][:2] == (f"/secours-tache/{nom}", f"{nom}.yml")
    assert github[0][2] == {**rt.inputs_tache(nom, demande), "secours": "true"}


def test_parametres_transmis_a_github_existent_dans_le_workflow():
    import yaml
    for nom in rt.TACHES:
        with open(os.path.join(ICI, ".github", "workflows", f"{nom}.yml"), encoding="utf-8") as f:
            wf = yaml.safe_load(f)
        entrees = set(wf[True]["workflow_dispatch"]["inputs"])
        exemple = {"gencod": "1", "code": "0" * 18}
        assert {*rt.inputs_tache(nom, exemple), "secours"} == entrees
        execution = next(j for n, j in wf["jobs"].items() if n != "telephone")
        if nom == "anticipation_commandes":   # GitHub doit pouvoir la reprendre vite
            assert rt.TACHES[nom] < 10 * 60
        else:
            assert execution["timeout-minutes"] * 60 == rt.TACHES[nom]
    assert {f"taches/{n}" for n in rt.TACHES} <= set(redemarrage_relais.FILES)
    with open(os.path.join(ICI, "cloudflare/gmail-push-worker/src/index.js"), encoding="utf-8") as f:
        bloc = re.search(r"const TACHES = new Set\(\[(.*?)\]\)", f.read(), re.S).group(1)
    assert set(re.findall(r"'(\w+)'", bloc)) == set(rt.TACHES)


@pytest.mark.parametrize("echecs, repasse", [
    ("anticipation_commandes.py", True),
    ("anticipation_commandes.py anticipation_commandes.py:anticipation", False),   # mail parti
    ("anticipation_commandes.py:incident", False),   # incident sans effet sur l'envoi
])
def test_anticipation_repassee_seulement_sans_mail(env, monkeypatch, echecs, repasse):
    monkeypatch.setenv("ECHECS", echecs)
    assert bool(_lancer(env, "anticipation_commandes")[1]) == repasse


def test_etat_d_une_demande(env, monkeypatch):
    tmp_path, _ = env
    nom, dossier = "anticipation_commandes", tmp_path / "taches" / "anticipation_commandes"
    assert rt.etat_demande("cron-1") == 404
    rt.deposer_tache(nom, rt.inputs_tache(nom, {}), "cron-1")
    assert rt.etat_demande("cron-1") == 202
    # Échec, et GitHub injoignable : toujours pas finie.
    monkeypatch.setenv("ECHECS", "anticipation_commandes.py")
    reprise = rt.workflow_sur_github
    monkeypatch.setattr(rt, "workflow_sur_github", lambda *a: False)
    rt.executer_tache(nom, str(next(dossier.glob("*.json"))))
    assert rt.etat_demande("cron-1") == 202
    monkeypatch.setattr(rt, "workflow_sur_github", reprise)
    rt.repasser_taches(nom)
    assert rt.etat_demande("cron-1") == 200
    monkeypatch.setenv("ECHECS", "")
    rt.deposer_tache(nom, rt.inputs_tache(nom, {}), "cron-2")
    rt.executer_tache(nom, str(next(dossier.glob("*.json"))))
    assert rt.etat_demande("cron-2") == 200


def test_interrompue_puis_reprise_sur_github(env):
    tmp_path, github = env
    dossier = tmp_path / "taches" / "routine_soir"
    dossier.mkdir(parents=True)
    (dossier / "1.json.en_cours").write_text(json.dumps(
        {"inputs": rt.inputs_tache("routine_soir", {}), "recue": time.time(), "restantes": ["4", "5"]}))
    arret = threading.Event()
    t = threading.Thread(target=rt.boucle_taches, args=("routine_soir", arret))
    t.start()
    fin = time.time() + 10
    while not github and time.time() < fin:
        time.sleep(0.05)
    arret.set()
    t.join(5)
    assert github[0][2]["etapes"] == "4,5" and list(dossier.iterdir()) == []


def test_http(env, monkeypatch):
    tmp_path, _ = env
    monkeypatch.setenv("TELEPHONE_TOKEN", "secret")
    serveur = ThreadingHTTPServer(("127.0.0.1", 0), rt.creer_gestionnaire(queue.Queue()))
    threading.Thread(target=serveur.serve_forever, daemon=True).start()

    def envoyer(nom, corps, jeton="secret", numero="7-1", expire=None):
        req = urllib.request.Request(
            f"http://127.0.0.1:{serveur.server_port}/tache/{nom}", data=json.dumps(corps).encode(),
            headers={"Authorization": f"Bearer {jeton}", "X-Demande": numero,
                     "X-Expire": str(expire or time.time() + 5)})
        try:
            return urllib.request.urlopen(req, timeout=5).status
        except urllib.error.HTTPError as e:
            return e.code
    try:
        assert envoyer("manquants", {}, "mauvais") == 403
        assert envoyer("inconnue", {}) == 404
        assert envoyer("ajouter_nomenclature", {"gencod": "12", "code": "34"}) == 400
        assert envoyer("routine_soir", {"date": "24/12"}) == 400
        assert envoyer("manquants", {"secours": False}) == 202
        assert envoyer("manquants", {"secours": False}) == 202      # même demande renvoyée
        assert len(list((tmp_path / "taches" / "manquants").iterdir())) == 1
        assert envoyer("manquants", {}, numero="9-1", expire=time.time() - 30) == 409
        assert envoyer("manquants", {}, numero="8-1") == 202
        assert len(list((tmp_path / "taches" / "manquants").iterdir())) == 2

        def etat(numero, jeton="secret"):
            req = urllib.request.Request(f"http://127.0.0.1:{serveur.server_port}/etat/{numero}",
                                         headers={"Authorization": f"Bearer {jeton}"})
            try:
                return urllib.request.urlopen(req, timeout=5).status
            except urllib.error.HTTPError as e:
                return e.code
        assert [etat("8-1"), etat("absente"), etat("8-1", "mauvais"), etat("../x")] == [202, 404, 403, 404]
    finally:
        serveur.shutdown()


def test_journal_des_taches_depose_sur_drive(env, monkeypatch):
    import googleapiclient.http as gh
    from test_journal_runs import _Dl, _Drive
    monkeypatch.setattr(gh, "MediaIoBaseDownload", _Dl)
    tmp_path, _ = env
    monkeypatch.setenv("ECHECS", "cumul_ventes_semaine.py")
    _lancer(env, "cumul_ventes_semaine")
    interrompu = journal_runs.Tampon("relais_telephone")
    interrompu.ecrire("relais prêt")
    drive = _Drive()
    journal_runs.deposer_tampons(drive, "racine")
    journal_runs.reprendre_tampons()
    journal_runs.deposer_tampons(drive, "racine")
    assert list((tmp_path / "journaux").iterdir()) == []
    jour = time.strftime("%Y-%m-%d")
    fichiers = {n: c.decode() for n, _, c in drive.objets.values() if n.endswith(".txt")}
    assert set(fichiers) == {f"logs_cumul_ventes_semaine_{jour}.txt", f"logs_relais_telephone_{jour}.txt"}
    texte = fichiers[f"logs_cumul_ventes_semaine_{jour}.txt"]
    assert "| Téléphone |" in texte and "étape 1 : code 1" in texte and "→ GitHub" in texte
    assert {"Archives", "logs_WF", "cumul_ventes_semaine"} <= {n for n, _, _ in drive.objets.values()}


def test_journal_garde_sans_reseau(env, monkeypatch):
    tmp_path, _ = env
    t = journal_runs.Tampon("manquants")
    t.ecrire("x")
    t.fermer()
    monkeypatch.setattr(journal_runs, "deposer_wf", lambda *a: False)
    journal_runs.deposer_tampons(None, "racine")
    assert len(journal_runs.tampons_prets()) == 1


def _instant(texte):
    return rt.datetime.datetime.fromisoformat(texte).replace(tzinfo=rt._TZ_PARIS).timestamp()


@pytest.mark.parametrize("quand, lance", [
    ("2026-12-29T05:59:00.4", True), ("2026-12-29T05:59:59", True),   # mardi
    ("2026-12-29T05:58:59.9", False), ("2026-12-29T06:00:00", False),
    ("2026-12-29T04:59:10", False),
    ("2026-12-30T04:59:00", True), ("2026-12-30T05:59:00", False),    # exception : 4 h 59
    ("2026-12-31T04:59:00", False), ("2026-12-31T05:59:00", True),
    ("2027-01-02T04:59:00", True), ("2027-01-02T05:59:00", False),    # samedi
    ("2027-01-03T05:59:00", False), ("2026-07-01T05:59:00", True),    # dimanche ; été
])
def test_planning_du_telephone(env, quand, lance):
    tmp_path, _ = env
    dossier = tmp_path / "taches" / "anticipation_commandes"
    instant = _instant(quand)
    rt.lancer_planning(instant)
    rt.lancer_planning(instant)   # une seule fois
    assert (len(list(dossier.glob("*.json"))) if dossier.exists() else 0) == int(lance)
    if lance:
        # La demande du worker (heure du cron en ms) porte le même numéro.
        numero = f"cron-anticipation_commandes-{int(instant // 60 * 60 * 1000)}"
        rt.deposer_tache("anticipation_commandes", rt.inputs_tache("anticipation_commandes", {}), numero)
        assert len(list(dossier.glob("*.json"))) == 1
        assert rt.etat_demande(numero) == 202


def test_planning_identique_a_celui_du_worker():
    with open(os.path.join(ICI, "cloudflare/gmail-push-worker/src/index.js"), encoding="utf-8") as f:
        source = f.read()
    dates = re.findall(r"\d\d/\d\d/\d{4}", re.search(r"const HORAIRE_SAMEDI = \[(.*?)\]", source)[1])
    assert set(dates) == {d.strftime("%d/%m/%Y") for d in rt.jours_fermes.HORAIRE_SAMEDI}
    worker = {(tuple(sorted((int(j) - 1) % 7 for j in jours.split(","))), int(heure))
              for jours, heure in re.findall(
                  r"nom: 'anticipation_commandes', jours: \[([\d, ]+)\], heure: (\d+)", source)}
    assert worker == {(jours, heure) for _, jours, heure, _ in rt.PLANNING}
    assert {minute for *_, minute in rt.PLANNING} == {59}


@pytest.mark.skipif(not shutil.which("node"), reason="node absent")
@pytest.mark.parametrize("cron, retard_ms", [
    ("59 2-4 * * *", 0), ("59 2-4 * * *", 38_412), ("59 2-4 * * *", 75_000), ("0 19-22 * * *", 12_345)])
def test_numero_du_worker_a_la_minute_pile(cron, retard_ms):
    with open(os.path.join(ICI, "cloudflare/gmail-push-worker/src/index.js"), encoding="utf-8") as f:
        fonction = re.search(r"function heurePrevue.*?\n}\n", f.read(), re.S).group()
    prevue = int(_instant("2026-12-31T05:59:00" if cron.startswith("59") else "2026-12-31T21:00:00")) * 1000
    sortie = subprocess.run(["node", "-e", "const MINUTE_MS = 60000, HEURE_MS = 3600000;" + fonction
                             + f"console.log(heurePrevue('{cron}', {prevue + retard_ms}))"],
                            capture_output=True, text=True, check=True).stdout
    assert int(sortie) == prevue
