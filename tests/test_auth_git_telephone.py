"""Mise à jour du code du téléphone quand le dépôt est privé."""
import os
import subprocess

import relais_telephone as rt

ICI = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _identifiants(tmp_path, **env):
    r = subprocess.run(
        ["git", "-c", "credential.helper=", "-c", f"credential.https://github.com.helper={rt.AUTH_GIT}",
         "credential", "fill"], input="protocol=https\nhost=github.com\n\n", text=True,
        capture_output=True, cwd=tmp_path,
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), "GIT_TERMINAL_PROMPT": "0",
             "GIT_CONFIG_NOSYSTEM": "1", **env})
    return r.stdout


def test_jeton_de_l_environnement_ou_du_fichier(tmp_path):
    (tmp_path / ".auto_prepa.env").write_text("GH_PAT='du_fichier'\n")
    assert "password=de_l_env\n" in _identifiants(tmp_path, GH_PAT="de_l_env")
    sortie = _identifiants(tmp_path)
    assert "username=x-access-token\n" in sortie and "password=du_fichier\n" in sortie


def test_meme_reglage_dans_l_installeur():
    with open(os.path.join(ICI, "telephone", "installer.sh"), encoding="utf-8") as f:
        assert f"AUTH_GIT='{rt.AUTH_GIT}'" in f.read()


def test_pull_avec_le_reglage(tmp_path, monkeypatch):
    def git(*a):
        subprocess.run(["git", *a], check=True, capture_output=True)
    source, copie = str(tmp_path / "source"), str(tmp_path / "copie")
    git("init", "-q", source)
    commit = ("-C", source, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
              "commit", "-q", "--allow-empty", "-m", "x")
    git(*commit)
    git("clone", "-q", source, copie)
    git(*commit)
    messages = []
    monkeypatch.setattr(rt, "ICI", copie)
    monkeypatch.setattr(rt, "journal", messages.append)
    rt.mettre_a_jour_code()
    assert len(messages) == 1 and messages[0].startswith("code mis à jour")
    lu = subprocess.run(["git", "-C", copie, "config", "credential.https://github.com.helper"],
                        capture_output=True, text=True).stdout
    assert lu.strip() == rt.AUTH_GIT
