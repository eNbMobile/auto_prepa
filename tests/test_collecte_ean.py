"""collecte_ean.py avec un faux Drive."""
import datetime
import io
import json
import re
import urllib.error

import pytest

import collecte_ean as ce

EAN = "3256221310542"
AUTRE = "3661218206447"


class _Req:
    def __init__(self, f):
        self.execute = lambda num_retries=0: f()


class Drive:
    """Fichiers {id: (nom, parent, contenu)} ; contenu None = dossier."""

    def __init__(self, bons, visuels=(), traites=(), produits={"0000000000000": ["x", 1]}, jour="28_12/12_2026"):
        self.f = {"data": ("data", "config", None), "m": (jour[6:], "bdc", None),
                  "j": (jour[:5], "m", None),
                  "p": ("produits_commandes.json", "data", json.dumps(produits).encode()),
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
    assert drive.ecrits == ["visuels_ean.json", "fichiers_traites.json", "produits_commandes.json"]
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


def _bon(*produits):
    return "\n".join(f" {q}               {libelle}   dont TVA\n              {ean}" for ean, libelle, q in produits).encode()


def test_premier_comptage_puis_liste_envoyee(lancer, monkeypatch, capsys):
    envois = []

    def ouvrir(req, timeout):
        envois.append((req.get_method(), json.loads(req.data)))
        return io.BytesIO(b'{"manquants": 1}')
    monkeypatch.setattr(ce.urllib.request, "urlopen", ouvrir)
    monkeypatch.setenv("URL_LISTE_VISUELS", "https://x/liste-visuels?token=secret")
    ancien = {"ean": "3000000000007", "bdc_numero": "0", "date_bdc": "x", "drive_file_id": "0"}
    hier = (datetime.date.today() - datetime.timedelta(days=1)).strftime("%d_%m/%m_%Y")
    bons = {"1": _bon((EAN, "Velouté", 5)),
            "2": _bon((EAN, "Velouté", 1), (AUTRE, "Pommes", 9), ("2000000000008", "Au poids", 1),
                      (ce.FRAIS_PREPARATION, "FRAIS", 1))}
    drive = Drive(bons, [ancien], ["1"], produits={}, jour=hier)
    lancer(drive)
    produits = json.loads(drive.f["p"][2])
    assert produits[EAN] == ["Velouté", 2] and produits[AUTRE] == ["Pommes", 1]   # bons, pas quantités
    assert envois == [("PUT", [[EAN, "Velouté"], [AUTRE, "Pommes"], ["3000000000007", ""]])]
    # Passage suivant : un bon déjà lu n'est plus recompté.
    lancer(drive)
    assert json.loads(drive.f["p"][2]) == produits and "secret" not in capsys.readouterr().out


def test_en_tete_client_jamais_dans_la_liste():
    etat = ce.Etat.__new__(ce.Etat)
    telephone = next(t for t in (f"0033612345{n:03d}" for n in range(100)) if ce.valider_ean13(t))
    texte = (f"Tel : {telephone}\n 12               M. EXEMPLE\n              {EAN}\n"
             + _bon((AUTRE, "Pommes", 1)).decode())
    etat.produits, etat.visuels = {}, [{"ean": telephone}]
    etat.compter(texte, ce.extraire_eans(texte))
    assert etat.a_illustrer() == [[EAN, ""], [AUTRE, "Pommes"]]


def test_bons_anciens_pas_recomptes(lancer):
    drive = Drive({"1": _bon((EAN, "Velouté", 1))}, traites=["1"], produits={}, jour="01_01/01_2020")
    lancer(drive)
    assert "1" not in drive.lus


def test_liste_refusee_sans_effet(lancer, monkeypatch, capsys):
    def refus(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 500, "", {}, None)
    monkeypatch.setattr(ce.urllib.request, "urlopen", refus)
    monkeypatch.setenv("URL_LISTE_VISUELS", "https://x/?token=secret")
    lancer(Drive({}))
    sortie = capsys.readouterr().out
    assert "non envoyée (HTTPError 500)" in sortie and "secret" not in sortie
