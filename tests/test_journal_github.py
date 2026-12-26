import glob
import io
import json
import os
import re
import zipfile

import yaml

import confier_telephone
import journal_github as jg

DOSSIER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".github", "workflows")


def test_tous_les_workflows_sont_journalises():
    noms = {}
    for chemin in glob.glob(os.path.join(DOSSIER, "*.yml")):
        with open(chemin, encoding="utf-8") as f:
            noms[os.path.basename(chemin)] = yaml.safe_load(f)
    journal = noms.pop("journal_workflows.yml")
    assert set(journal[True]["workflow_run"]["workflows"]) == {w["name"] for w in noms.values()}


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
