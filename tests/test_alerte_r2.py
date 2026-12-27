"""Alerte R2 : par le worker (téléphone) ou directement (GitHub)."""
import io
import json
import os
from datetime import datetime, timezone

import pytest

import alerte_r2

REPONSE = {"errors": None, "data": {"viewer": {"accounts": [{
    "r2OperationsAdaptiveGroups": [
        {"sum": {"requests": 7}, "dimensions": {"actionType": "PutObject"}},
        {"sum": {"requests": 900}, "dimensions": {"actionType": "GetObject"}}],
    "r2StorageAdaptiveGroups": [
        {"max": {"payloadSize": 100, "metadataSize": 1}, "dimensions": {"bucketName": "b"}}]}]}}}


@pytest.mark.parametrize("url", [None, "https://worker.invalid/consommation-r2?token=x"])
def test_consommation(monkeypatch, url):
    demandes = []
    monkeypatch.delenv("CONSOMMATION_R2_URL", raising=False)
    if url:
        monkeypatch.setenv("CONSOMMATION_R2_URL", url)
    monkeypatch.setattr(alerte_r2.urllib.request, "urlopen", lambda req, timeout: (
        demandes.append(req), io.BytesIO(json.dumps(REPONSE).encode()))[1])
    jour = datetime(2026, 12, 27, tzinfo=timezone.utc)
    assert alerte_r2._consommation("compte", "jeton", jour, jour) == {
        "Stockage": 101, "Opérations de classe A": 7, "Opérations de classe B": 900}
    corps = json.loads(demandes[0].data)
    if url:
        assert demandes[0].full_url == url and not demandes[0].has_header("Authorization")
        assert corps == {"debut": "2026-12-27T00:00:00Z", "fin": "2026-12-27T00:00:00Z"}
    else:
        assert demandes[0].get_header("Authorization") == "Bearer jeton"
        assert corps["variables"]["compte"] == "compte"


def test_meme_requete_dans_le_worker():
    racine = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(racine, "cloudflare/gmail-push-worker/src/index.js"), encoding="utf-8") as f:
        assert f"const REQUETE_R2 = `{alerte_r2.REQUETE}`;" in f.read()
