import io
import json
import re
import zipfile

import pytest

import confier_telephone
import journal_github as jg


def _run(id, cree, maj, chemin="manquants.yml", statut="completed"):
    return {"id": id, "event": "schedule", "created_at": cree, "updated_at": maj, "status": statut,
            "conclusion": "success", "path": f".github/workflows/{chemin}"}


def _passage(monkeypatch, runs, fins, depose=True):
    """Un passage du 26 à 22 h, le précédent réussi datant du 25 à 22 h."""
    def api(chemin):
        if chemin.endswith("/logs"):
            raise RuntimeError
        if "/jobs?" in chemin:
            numero = int(chemin.split("/runs/")[1].split("/")[0])
            return json.dumps({"jobs": [{"name": "j", "conclusion": "success",
                                         "completed_at": fins[numero]}]})
        if "/workflows/" in chemin:
            return json.dumps({"workflow_runs": [{"created_at": "2026-12-25T22:00:00Z"}]})
        if "created=" in chemin:
            page = int(re.search(r"&page=(\d+)", chemin).group(1))
            de, a = chemin.split("created=")[1].split("..")
            lot = [r for r in runs if de <= r["created_at"] <= a]
            return json.dumps({"workflow_runs": lot[(page - 1) * 100:page * 100]})
        return json.dumps({"created_at": "2026-12-26T22:00:00Z"})
    deposes = []
    monkeypatch.setattr(jg, "api", api)
    monkeypatch.setattr(jg, "PAUSE_S", 0)
    monkeypatch.setenv("GITHUB_REPOSITORY", "a/b")
    monkeypatch.setenv("GITHUB_RUN_ID", "99")
    monkeypatch.setenv("DRIVE_CONFIG_FOLDER_ID", "d")
    monkeypatch.setattr(jg.journal_runs, "service_drive", lambda: None)
    monkeypatch.setattr(jg.journal_runs, "deposer_wf",
                        lambda svc, dossier, nom, blocs: deposes.append((nom, blocs)) or depose)
    jg.main()
    return {(nom, b[:10]): [int(re.search(r"début du run (\d+)", x).group(1)) for x in b_]
            for nom, b_ in deposes for b in b_[:1]}


def test_runs_termines_depuis_le_dernier_passage(monkeypatch):
    runs = [
        _run(1, "2026-12-25T21:50:00Z", "2026-12-25T21:55:00Z"),                      # passage précédent
        _run(2, "2026-12-25T21:59:00Z", "2026-12-25T22:05:00Z"),                      # à cheval
        _run(3, "2026-12-26T08:00:00Z", "2026-12-26T08:01:00Z"),
        _run(4, "2026-12-26T09:00:00Z", "2026-12-26T09:01:00Z", "auto_prepa.yml"),
        _run(5, "2026-12-26T21:59:00Z", "2026-12-26T22:01:00Z"),                      # passage suivant
        _run(6, "2026-12-26T21:59:30Z", "2026-12-26T21:59:30Z", statut="in_progress"),
        _run(7, "2026-12-26T10:00:00Z", "2026-12-26T10:01:00Z", "journal_workflows.yml"),
        _run(8, "2026-12-24T10:00:00Z", "2026-12-26T12:00:00Z"),                      # modifié après coup
    ]
    fins = {r["id"]: r["updated_at"] for r in runs} | {8: "2026-12-24T10:01:00Z"}
    assert _passage(monkeypatch, runs, fins) == {
        ("manquants", "2026-12-25"): [2], ("manquants", "2026-12-26"): [3], ("auto_prepa", "2026-12-26"): [4]}


def test_plus_de_cent_runs(monkeypatch):
    runs = [_run(i, "2026-12-26T08:00:00Z", "2026-12-26T08:01:00Z") for i in range(1, 251)]
    recus = _passage(monkeypatch, runs, {r["id"]: r["updated_at"] for r in runs})
    assert sorted(recus[("manquants", "2026-12-26")]) == list(range(1, 251))


def test_depot_en_echec_signale(monkeypatch):
    runs = [_run(1, "2026-12-26T08:00:00Z", "2026-12-26T08:01:00Z")]
    with pytest.raises(SystemExit):
        _passage(monkeypatch, runs, {1: "2026-12-26T08:01:00Z"}, depose=False)


def test_log_complet_sans_l_habillage():
    log = ("\ufeff2026-12-25T23:30:00.1Z ##[group]Run python3 x.py\n"
           "2026-12-25T23:30:00.2Z \x1b[36;1mpython3 x.py\x1b[0m\n"
           "2026-12-25T23:30:00.3Z   JETON: ***\n"
           "2026-12-25T23:30:00.4Z ##[endgroup]\n"
           "2026-12-25T23:30:01.0Z résultat\n"
           "2026-12-25T23:30:02.0Z ##[error]Process completed with exit code 1.\n")
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("0_calcul.txt", log)
        z.writestr("calcul/system.txt", "ignoré")
    run = {"id": 5, "event": "schedule", "created_at": "2026-12-25T23:29:00Z",
           "updated_at": "2026-12-25T23:31:00Z", "conclusion": "failure", "html_url": "u"}
    jobs = [{"name": "calcul", "conclusion": "failure",
             "steps": [{"name": "Calculer", "conclusion": "failure"}, {"name": "a", "conclusion": "success"}]}]
    assert jg.construire(run, jobs, archive).splitlines() == [
        "2026-12-26 00:29:00 | GH | début du run 5 (schedule, essai 1)",
        "2026-12-26 00:30:00 | GH | [calcul] ▶ Run python3 x.py",
        "2026-12-26 00:30:01 | GH | [calcul] résultat",
        "2026-12-26 00:30:02 | GH | [calcul] ##[error]Process completed with exit code 1.",
        "2026-12-26 00:31:00 | GH | [calcul] étape « Calculer » : failure",
        "2026-12-26 00:31:00 | GH | [calcul] failure",
        "2026-12-26 00:31:00 | GH | fin du run : failure — u",
    ]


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
                           (["incertain"] + ["absent"] * 7, ("0", 8))):
        dossier = tmp_path / str(len(etats)) / (etats[0] + etats[-1])
        dossier.mkdir(parents=True)
        assert _confier(monkeypatch, dossier, etats) == attendu


def test_jeton_jamais_affiche(monkeypatch):
    monkeypatch.setenv("JETON", "secret")
    monkeypatch.setattr(confier_telephone, "URL_WORKER", "http://127.0.0.1:9")
    assert "secret" not in confier_telephone.proposer("manquants", {}, "1")
