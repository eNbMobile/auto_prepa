"""Envoi des fichiers config vers Drive (ecrire_config_drive)."""
import controle_stocks as cs


class _Requete:
    def __init__(self, media):
        self.media = media

    def execute(self, num_retries=0):
        _Drive.envois.append((self.media, num_retries))


class _Drive:
    envois = []

    def files(self):
        return self

    def update(self, fileId, media_body):
        return _Requete(media_body)


def _ecrire(monkeypatch, contenu):
    _Drive.envois = []
    monkeypatch.setattr(cs, "_get_drive_service", _Drive)
    monkeypatch.setattr(cs, "DRIVE_CONFIG_FOLDER_ID", "dossier")
    monkeypatch.setattr(cs, "_config_drive_index", {"f.csv": "id"})
    monkeypatch.setattr(cs, "_config_drive_cache", {})
    assert cs.ecrire_config_drive("f.csv", contenu)
    return _Drive.envois[0]


def test_gros_fichier_envoye_par_morceaux_avec_reprises(monkeypatch):
    contenu = "1234567890123;026500000000000000\r\n" * 100_000
    media, reprises = _ecrire(monkeypatch, contenu)
    assert media.resumable() and media.chunksize() == 1024 * 1024
    assert media.getbytes(0, media.size()) == contenu.encode("utf-8")
    assert reprises >= 1


def test_fichier_vide_envoye_d_un_bloc(monkeypatch):
    media, _ = _ecrire(monkeypatch, "")
    assert not media.resumable()


def test_erreur_http_sans_url_dans_le_journal(monkeypatch, capsys):
    from googleapiclient.errors import HttpError
    from httplib2 import Response

    def echec(self, num_retries=0):
        raise HttpError(Response({"status": 503}), b"", uri="https://exemple/identifiant")
    monkeypatch.setattr(_Requete, "execute", echec)
    monkeypatch.setattr(cs, "_get_drive_service", _Drive)
    monkeypatch.setattr(cs, "DRIVE_CONFIG_FOLDER_ID", "dossier")
    monkeypatch.setattr(cs, "_config_drive_index", {"f.csv": "id"})
    assert not cs.ecrire_config_drive("f.csv", "a;b\n")
    sortie = capsys.readouterr().out
    assert "HTTP 503" in sortie and "identifiant" not in sortie
