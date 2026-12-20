import io

import auto_prepa as ap


class _FauxDrive:
    def __init__(self, fichiers):
        self.fichiers = fichiers

    def files(self):
        return self

    def list(self, **k):
        return self

    def execute(self):
        return {"files": [{"name": n, "md5Checksum": m} for n, m in self.fichiers.items()]}


def test_generation_en_memoire_reutilise_les_tables(monkeypatch, tmp_path):
    recu = {}

    class FauxMoteur:
        def __init__(self, dossier):
            recu["dossier"] = dossier

        def executer(self, tables=None):
            recu["tables"] = tables
            print("bon genere")

    monkeypatch.setattr(ap, "WORK_DIR", str(tmp_path))
    monkeypatch.setattr(ap, "_TABLES_MOTEUR", "tables")
    monkeypatch.setattr(ap.prepa_drive_degrade, "Moteur", FauxMoteur)
    r = ap._generer_en_memoire()
    assert r.returncode == 0 and "bon genere" in r.stdout
    assert recu == {"dossier": str(tmp_path), "tables": "tables"}


def test_generation_en_memoire_plantage(monkeypatch):
    class FauxMoteur:
        def __init__(self, dossier):
            pass

        def executer(self, tables=None):
            raise ValueError("boum")

    monkeypatch.setattr(ap.prepa_drive_degrade, "Moteur", FauxMoteur)
    r = ap._generer_en_memoire()
    assert r.returncode == 1 and "boum" in r.stderr


def _prechauffage(monkeypatch, entree):
    monkeypatch.setattr(ap, "_preparer_run", lambda: "creds")
    monkeypatch.setattr(ap, "config_manquante", lambda: False)
    monkeypatch.setattr(ap, "MOTEUR_PREPA", "python")
    monkeypatch.setattr(ap.prepa_drive_degrade, "charger_tables", lambda d: "tables")
    monkeypatch.setattr(ap, "_EMPREINTES_MEMO", (object(), {"a.csv": "1"}))
    monkeypatch.setattr(ap, "_TABLES_MOTEUR", None)
    monkeypatch.setattr(ap.sys, "stdin", io.StringIO(entree))
    monkeypatch.setattr(ap, "build", lambda *a, **k: object())
    monkeypatch.setattr(ap, "commandes_annulees", lambda d: set())


def test_prechauffage_attend_le_signal(monkeypatch, capsys):
    _prechauffage(monkeypatch, "go\n")
    assert ap._prechauffer() == "creds"
    assert ap._TABLES_MOTEUR == "tables" and ap._EMPREINTES_PRECHAUFFE == {"a.csv": "1"}
    sortie = capsys.readouterr().out
    assert sortie.index("prechargement pret") < sortie.index("depart")


def test_prechauffage_arrete_sans_signal(monkeypatch):
    _prechauffage(monkeypatch, "")
    try:
        ap._prechauffer()
        assert False, "aurait du s'arreter"
    except SystemExit as e:
        assert e.code == 0


def _verification(monkeypatch, sur_drive):
    noms = ap._noms_config_surveilles()
    avant = {n: "v1" for n in noms}
    monkeypatch.setattr(ap, "_EMPREINTES_PRECHAUFFE", avant)
    monkeypatch.setattr(ap, "_EMPREINTES_MEMO", (None, None))
    monkeypatch.setattr(ap, "_TABLES_MOTEUR", "tables")
    recharges = []
    for f in ("_charger_config", "_charger_gmail_filters", "telecharger_config_drive"):
        monkeypatch.setattr(ap, f, lambda svc, f=f: recharges.append(f))
    ap._verifier_config_prechauffee(_FauxDrive(sur_drive(noms)))
    return recharges


def test_config_prechauffee_a_jour(monkeypatch):
    recharges = _verification(monkeypatch, lambda noms: {n: "v1" for n in noms})
    assert recharges == [] and ap._TABLES_MOTEUR == "tables"


def test_config_modifiee_depuis_le_prechauffage(monkeypatch):
    def modifiee(noms):
        d = {n: "v1" for n in noms}
        d["gencod_adresses.csv"] = "v2"
        return d
    recharges = _verification(monkeypatch, modifiee)
    assert len(recharges) == 3 and ap._TABLES_MOTEUR is None


def test_registre_annulations_retenu(monkeypatch):
    appels = []
    monkeypatch.setattr(ap, "_ID_REGISTRE_ANNULATIONS", None)
    monkeypatch.setattr(ap, "_dossier_annulations", lambda d, creer=False: appels.append("dossier") or "dos")

    class Drive:
        def files(self):
            return self

        def list(self, **k):
            appels.append("list")
            return self

        def execute(self):
            return {"files": [{"id": "reg"}]}

    contenus = {"reg": "123;2026-12-20\n"}

    def telecharger(d, fid):
        appels.append(("get", fid))
        if fid not in contenus:
            raise IOError("404")
        return contenus[fid]
    monkeypatch.setattr(ap, "_telecharger_texte", telecharger)
    assert ap._lire_registre_annulations(Drive()) == ({"123": "2026-12-20"}, "reg")
    assert appels == ["dossier", "list", ("get", "reg")]
    appels.clear()
    assert ap._lire_registre_annulations(Drive())[1] == "reg"
    assert appels == [("get", "reg")]
    # registre disparu : recherche complete
    appels.clear()
    del contenus["reg"]
    assert ap._lire_registre_annulations(Drive()) == ({}, None)
    assert appels[:3] == [("get", "reg"), "dossier", "list"]
