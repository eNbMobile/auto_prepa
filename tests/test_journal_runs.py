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


def _textes(drive):
    return {n: c.decode() for n, _, c in drive.objets.values() if n.endswith(".txt")}


def test_run_du_telephone_confie_au_relais_meme_interrompu(monkeypatch):
    import googleapiclient.http as gh
    monkeypatch.setattr(gh, "MediaIoBaseDownload", _Dl)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("ANTICIPATION_LOCALE", "x")
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    drive = _Drive()
    jr.demarrer()
    print("avant la commande")
    jr.debut_run()
    print("commande traitée")
    jr.ajouter("Traceback\n  ligne 1\nErreur")
    jr.deposer_tampons(drive, "racine")
    assert _textes(drive) == {}            # run en cours
    assert jr.fin_run()
    assert jr.deposer_tampons(drive, "racine")
    (nom, texte), = _textes(drive).items()
    assert nom.startswith("logs_BDC_") and len(texte.splitlines()) == 5
    assert all(l[4] == "-" and " | Téléphone | " in l for l in texte.splitlines())
    assert not jr.fin_run()
    # Run tué : ses lignes sont reprises.
    jr.debut_run()
    jr.ajouter("interrompu")
    jr._TAMPON = None
    jr.reprendre_tampons()
    jr.deposer_tampons(drive, "racine")
    assert "interrompu" in list(_textes(drive).values())[0]


def test_bloc_ecrase_par_un_depot_simultane_est_redepose(monkeypatch):
    import googleapiclient.http as gh
    monkeypatch.setattr(gh, "MediaIoBaseDownload", _Dl)
    drive = _Drive()
    pauses = []

    def ecrasement(_):
        if not pauses:
            for i, (n, p, _c) in drive.objets.items():
                if n.endswith(".txt"):
                    drive.objets[i] = (n, p, b"autre\n")
        pauses.append(1)
    monkeypatch.setattr(jr.time, "sleep", ecrasement)
    assert jr.deposer_wf(drive, "racine", "manquants", ["2026-12-26 x\n"])
    assert list(_textes(drive).values()) == ["autre\n2026-12-26 x\n"]


def test_un_journal_en_erreur_ne_bloque_pas_les_autres(monkeypatch):
    for nom in ("a", "b"):
        t = jr.Tampon(nom)
        t.ecrire("x")
        t.fermer()
    faits = []

    def deposer(svc, racine, nom, blocs):
        if nom == "a":
            raise OSError
        return faits.append(nom) or True
    monkeypatch.setattr(jr, "deposer_wf", deposer)
    assert not jr.deposer_tampons(None, "racine")
    assert faits == ["b"] and len(jr.tampons_prets()) == 1


def test_lignes_de_masquage_exclues(monkeypatch):
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    jr._LIGNES.clear()
    jr.demarrer()
    print("::add-mask::secret")
    print("action")
    jr._arreter()
    assert len(jr._LIGNES) == 1 and jr._LIGNES[0].endswith("| action")
    jr._LIGNES.clear()
