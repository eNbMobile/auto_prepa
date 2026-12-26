"""Envoi par morceaux avec coupures (vraie bibliothèque Google, faux serveur)."""
import io
import json

import pytest
from googleapiclient.errors import HttpError
from googleapiclient.http import HttpRequest, MediaIoBaseUpload
from httplib2 import Response

import envoi_morceaux

DONNEES = bytes(range(256)) * 10          # 2560 octets, morceaux de 1000


class Serveur:
    """Reçoit comme Google ; `pannes` : {n° de requête: panne}."""

    def __init__(self, pannes):
        self.pannes, self.recu, self.n, self.termines = pannes, b"", 0, 0

    def request(self, uri, method="GET", body=None, headers=None, **_):
        self.n += 1
        panne = self.pannes.get(self.n) or self.pannes.get("toutes")
        if panne == "avant":
            raise TimeoutError("timed out")
        if isinstance(panne, int):
            return Response({"status": panne}), b"{}"
        if uri != "session":
            return Response({"status": 200, "location": "session"}), b""
        plage, total = {k.lower(): v for k, v in headers.items()}["content-range"].split()[1].split("/")
        if plage != "*" and len(self.recu) < int(total):
            corps = body.read() if hasattr(body, "read") else body
            assert int(plage.split("-")[0]) == len(self.recu)
            self.recu += corps
            self.termines += len(self.recu) == int(total)
        if panne == "après":              # reçu, mais la réponse se perd
            raise TimeoutError("timed out")
        if len(self.recu) == int(total):
            return Response({"status": 200}), json.dumps({"id": "x"}).encode()
        return Response({"status": 308, **({"range": f"bytes=0-{len(self.recu) - 1}"} if self.recu else {})}), b""


def _envoyer(monkeypatch, pannes):
    monkeypatch.setattr(envoi_morceaux, "PAUSE_S", 0)
    serveur = Serveur(pannes)
    media = MediaIoBaseUpload(io.BytesIO(DONNEES), mimetype="text/csv", chunksize=1000, resumable=True)
    requete = HttpRequest(serveur, lambda r, c: json.loads(c), "debut", method="POST",
                          body="{}", headers={}, resumable=media)
    return serveur, lambda: envoi_morceaux.envoyer(requete)


@pytest.mark.parametrize("pannes", [
    {}, {1: "avant"}, {2: "avant"}, {3: "après"}, {3: 503}, {1: 503},
    {4: "après"},                          # dernière réponse perdue : pas de second envoi
    {2: "avant", 3: "avant", 5: 503, 7: "après"},
])
def test_coupures(monkeypatch, pannes):
    serveur, envoyer = _envoyer(monkeypatch, pannes)
    assert envoyer() == {"id": "x"}
    assert serveur.recu == DONNEES and serveur.termines == 1


def test_abandon(monkeypatch):
    serveur, envoyer = _envoyer(monkeypatch, {"toutes": "avant"})
    with pytest.raises(TimeoutError):
        envoyer()
    assert serveur.n == envoi_morceaux.REPRISES + 1
    serveur, envoyer = _envoyer(monkeypatch, {2: 403})
    with pytest.raises(HttpError):
        envoyer()
    assert serveur.n == 2
