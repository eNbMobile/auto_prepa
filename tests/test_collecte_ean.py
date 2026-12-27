"""collecte_ean.py avec un faux Drive."""
import json
import re

import pytest

import collecte_ean as ce

EAN = "3256221310542"
AUTRE = "3661218206447"


class _Req:
    def __init__(self, f):
        self.execute = lambda num_retries=0: f()


class Drive:
    """Fichiers {id: (nom, parent, contenu)} ; contenu None = dossier."""

    def __init__(self, bons, visuels=(), traites=()):
        self.f = {"data": ("data", "config", None), "m": ("12_2026", "bdc", None),
                  "j": ("28_12", "m", None),
                  "v": ("visuels_ean.json", "data", json.dumps(list(visuels)).encode()),
                  "t": ("fichiers_traites.json", "data", json.dumps(list(traites)).encode()),
                  **{i: (f"BonDeCommande_{i}.pdf", "j", c) for i, c in bons.items()}}
        self.lus, self.ecrits = [], []

    def files(self):
        return self

    def list(self, q, pageToken=None, **_):
        parent = re.search(r"'(\w+)' in parents", q)[1]
        nom = re.search(r"name='([^']+)'", q)
        trouves = [{"id": i, "name": n} for i, (n, p, c) in self.f.items() if p == parent
                   and (not nom or n == nom[1]) and (c is None) == ("folder" in q)]
        debut = int(pageToken or 0)      # une entrée par page
        r = {"files": trouves[debut:debut + 1]}
        if debut + 1 < len(trouves):
            r["nextPageToken"] = str(debut + 1)
        return _Req(lambda: r)

    def get_media(self, fileId):
        self.lus.append(fileId)
        return _Req(lambda: self.f[fileId][2])

    def update(self, fileId, media_body):
        return fileId, media_body


@pytest.fixture
def lancer(monkeypatch):
    def executer(drive):
        def envoyer(requete):
            fid, media = requete
            nom, parent, _ = drive.f[fid]
            drive.f[fid] = (nom, parent, media.getbytes(0, media.size()))
            drive.ecrits.append(nom)
            return {"id": fid}
        monkeypatch.setattr(ce.cs, "_charger_config", lambda: None)
        monkeypatch.setattr(ce.cs, "_get_drive_service", lambda: drive)
        monkeypatch.setattr(ce.cs, "DRIVE_CONFIG_FOLDER_ID", "config")
        monkeypatch.setattr(ce.cs, "DRIVE_BDC_FOLDER_ID", "bdc")
        monkeypatch.setattr(ce.envoi_morceaux, "envoyer", envoyer)

        def lire(contenu):
            if contenu == b"illisible":
                raise RuntimeError
            return contenu.decode()
        monkeypatch.setattr(ce, "lire_pdf", lire)
        ce.main()
        return json.loads(drive.f["v"][2]), json.loads(drive.f["t"][2])
    return executer


def test_seuls_les_nouveaux_bons(lancer, capsys):
    ancien = {"ean": EAN, "bdc_numero": "1", "date_bdc": "x", "drive_file_id": "1"}
    drive = Drive({"1": b"", "2": f"{EAN} 1234567890123 {AUTRE}".encode(), "3": b"illisible"},
                  [ancien], ["1"])
    visuels, traites = lancer(drive)
    assert visuels == [ancien, {"ean": AUTRE, "bdc_numero": "2", "date_bdc": "28_12/12_2026",
                                "drive_file_id": "2"}]
    assert traites == ["1", "2"] and "1" not in drive.lus       # le 3 sera repris
    assert drive.ecrits == ["visuels_ean.json", "fichiers_traites.json"]
    assert "BonDeCommande" not in capsys.readouterr().out


def test_rien_de_nouveau_rien_d_ecrit(lancer):
    drive = Drive({"1": b""}, traites=["1"])
    lancer(drive)
    assert drive.ecrits == []


def test_etat_illisible_rien_d_ecrase(lancer):
    drive = Drive({"2": EAN.encode()})
    drive.f["v"] = ("visuels_ean.json", "data", b"{tronque")
    with pytest.raises(ValueError):
        lancer(drive)
    assert drive.ecrits == []


def test_tous_les_bons_en_echec(lancer):
    with pytest.raises(SystemExit):
        lancer(Drive({"3": b"illisible"}))


def test_eans():
    assert ce.extraire_eans(f"{EAN} 325-6221-310542 3256221310543") == [EAN, EAN]
