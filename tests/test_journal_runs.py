import io
import sys

import journal_runs as jr


class _Drive:
    """Drive minimal en memoire (dossiers et fichiers par nom)."""

    def __init__(self):
        self.objets = {}  # id -> (nom, parent, contenu)

    def files(self):
        return self

    def list(self, q, fields):
        nom = q.split("name='")[1].split("'")[0]
        parent = q.split("' in parents")[0].rsplit("'", 1)[1]
        trouves = [{"id": i} for i, (n, p, _) in self.objets.items() if n == nom and p == parent]
        return _Exec({"files": trouves})

    def create(self, body, fields, media_body=None):
        i = f"id{len(self.objets)}"
        contenu = media_body._fd.getvalue() if media_body else b""
        self.objets[i] = (body["name"], body["parents"][0], contenu)
        return _Exec({"id": i})

    def update(self, fileId, media_body):
        n, p, _ = self.objets[fileId]
        self.objets[fileId] = (n, p, media_body._fd.getvalue())
        return _Exec({})

    def get_media(self, fileId):
        return self.objets[fileId][2]


class _Exec:
    def __init__(self, r):
        self.r = r

    def execute(self):
        return self.r


class _Dl:
    def __init__(self, buf, contenu):
        buf.write(contenu)

    def next_chunk(self):
        return None, True


def test_journal_horodate_avec_executant_et_ajoute_sur_drive(monkeypatch):
    import googleapiclient.http as gh
    monkeypatch.setattr(gh, "MediaIoBaseDownload", _Dl)
    drive = _Drive()
    for executant, env in (("GH", "true"), ("Téléphone", None)):
        if env:
            monkeypatch.setenv("GITHUB_ACTIONS", env)
        else:
            monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
        sortie = io.StringIO()
        monkeypatch.setattr(sys, "stdout", sortie)
        jr.demarrer()
        print("1 nouvelle(s) commande(s) detectee(s) :")
        jr.deposer(drive, "racine")
        assert sys.stdout is sortie
    journaux = [(n, c.decode()) for n, p, c in drive.objets.values() if n.startswith("logs_BDC_")]
    assert len(journaux) == 1
    lignes = journaux[0][1].splitlines()
    assert lignes[0].endswith("| GH | 1 nouvelle(s) commande(s) detectee(s) :")
    assert lignes[1].endswith("| Téléphone | 1 nouvelle(s) commande(s) detectee(s) :")
    assert lignes[0][4] == "-" and lignes[0][13] == ":"
    dossiers = {n for n, p, c in drive.objets.values()}
    assert {"Archives", "logs_BDC"} <= dossiers


def test_lignes_de_masquage_exclues(monkeypatch):
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    jr._LIGNES.clear()
    jr.demarrer()
    print("::add-mask::secret")
    print("action")
    jr._arreter()
    assert len(jr._LIGNES) == 1 and jr._LIGNES[0].endswith("| action")
    jr._LIGNES.clear()
