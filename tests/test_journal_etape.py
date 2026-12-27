import glob
import os
import subprocess
import sys

import pytest
import yaml

import journal_etape as je

ICI = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKFLOWS = sorted(glob.glob(os.path.join(ICI, ".github", "workflows", "*.yml")))


@pytest.mark.parametrize("chemin", WORKFLOWS, ids=os.path.basename)
def test_chaque_workflow_ecrit_son_journal(chemin):
    with open(chemin, encoding="utf-8") as f:
        workflow = yaml.safe_load(f)
    assert "journal_etape.py {0}" in workflow["defaults"]["run"]["shell"]
    for job in workflow["jobs"].values():
        assert "checkout" in job["steps"][0]["uses"]          # journal_etape.py doit être là
        *etapes, derniere = job["steps"]
        assert derniere["run"].endswith("journal_etape.py\" --deposer")
        assert "always()" in derniere["if"] and derniere["continue-on-error"]
        assert not any("shell" in e for e in etapes)


def _etape(tmp_path, script, **env):
    chemin = tmp_path / "etape.sh"
    chemin.write_text(script)
    r = subprocess.run([sys.executable, os.path.join(ICI, "journal_etape.py"), str(chemin)],
                       capture_output=True, text=True,
                       env={"PATH": os.environ["PATH"], "RUNNER_TEMP": str(tmp_path), "GITHUB_JOB": "j", **env})
    journal = tmp_path / "journal.txt"
    return r, [l.split(" | ", 2) for l in journal.read_text().splitlines()] if journal.exists() else []


def test_sortie_erreurs_et_code(tmp_path):
    r, lignes = _etape(tmp_path, "# note\necho un\necho deux >&2\nexit 3\necho jamais\n")
    assert (r.returncode, r.stdout) == (3, "un\ndeux\n")
    assert [l[1:] for l in lignes] == [["GH", "[j] " + t] for t in
                                      ("▶ echo un", "un", "deux", "étape en échec (code 3)")]


def test_arret_a_la_premiere_erreur_comme_github(tmp_path):
    r, _ = _etape(tmp_path, "false\necho suite\n")
    assert (r.returncode, r.stdout) == (1, "")
    assert _etape(tmp_path, "false | true\necho suite\n")[0].stdout == "suite\n"


def test_valeurs_confidentielles_masquees(tmp_path):
    _etape(tmp_path, "echo '::add-mask::Dupont Jean'\n")
    _, lignes = _etape(tmp_path, "echo 'cde Dupont Jean abcdefgh rafraichi'\n",
                       GMAIL_PUSH_TOKEN="abcdefgh", GOOGLE_TOKEN_JSON='{"refresh_token": "rafraichi"}')
    texte = str(lignes)
    assert "cde *** *** ***" in texte
    assert not any(v in texte for v in ("Dupont", "abcdefgh", "rafraichi"))


def test_masques_courts_tardifs_et_du_job(tmp_path, monkeypatch):
    _etape(tmp_path, "echo avant Petit\nprintf '::add-mask::Petit\\r\\n'\necho 'fin de ligne\r'\n",
           GITHUB_TOKEN="ghs_abc", PUSH_RELAY_URL="https://relais.test")
    _, lignes = _etape(tmp_path, "echo Petit ghs_abc https://relais.test\n")   # sans env : retenus
    assert [l[2] for l in lignes][-1] == "[j] *** *** ***"
    assert "[j] fin de ligne" in [l[2] for l in lignes]
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    assert "Petit" not in je.Journal().masquer((tmp_path / "journal.txt").read_text())


def test_journal_impossible_sans_effet_sur_l_etape(tmp_path):
    r, _ = _etape(tmp_path, "echo ok\n", RUNNER_TEMP="/inexistant")
    assert (r.returncode, r.stdout) == (0, "ok\n")


def test_depot(tmp_path, monkeypatch):
    for nom, valeur in {"RUNNER_TEMP": str(tmp_path), "GITHUB_JOB": "j", "GITHUB_RUN_ID": "5",
                        "GITHUB_WORKFLOW_REF": "a/b/.github/workflows/manquants.yml@refs/heads/main",
                        "GITHUB_EVENT_NAME": "schedule", "GITHUB_RUN_ATTEMPT": "1",
                        "DRIVE_CONFIG_FOLDER_ID": "d", "STATUT": "success"}.items():
        monkeypatch.setenv(nom, valeur)
    (tmp_path / "journal.txt").write_text("2026-12-27 10:00:00 | GH | [j] fait\n")
    recus = []
    monkeypatch.setattr(je, "_bibliotheque_google", lambda: None)
    monkeypatch.setattr(je.journal_runs, "service_drive", lambda: None)
    monkeypatch.setattr(je.journal_runs, "_horodatage", lambda: "2026-12-27 10:01:00")
    monkeypatch.setattr(je.journal_runs, "deposer_wf",
                        lambda svc, dossier, nom, blocs: recus.append((nom, blocs)) or len(recus) > 1)
    assert je.deposer() == 0                                  # deuxième essai
    assert recus[0] == recus[1] == ("manquants", [
        "2026-12-27 10:00:00 | GH | [j] début du run 5 (schedule, essai 1)\n"
        "2026-12-27 10:00:00 | GH | [j] fait\n"
        "2026-12-27 10:01:00 | GH | [j] fin du run 5 (schedule, essai 1) : success\n"])
