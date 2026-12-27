"""Alerte R2 : par le worker (téléphone) ou directement (GitHub)."""
import base64
import email
import io
import json
import os
from datetime import datetime, timezone
from unittest import mock

import pytest

import alerte_r2
import alerte_telephone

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


@pytest.mark.parametrize("technique, attendu", [
    ("technique@example.invalid", "technique@example.invalid"),
    (None, "principal@example.invalid")])   # clé absente : l'alerte part quand même
@pytest.mark.parametrize("alerte", ["telephone", "r2"])
def test_destinataire_des_alertes(monkeypatch, alerte, technique, attendu):
    cs = alerte_r2.cs
    cfg = {"drive_controle_folder_id": "c", "drive_bdc_folder_id": "b",
           "email_destinataire": "principal@example.invalid",
           "email_destinataire_2": "copie@example.invalid"}
    if technique:
        cfg["email_technique"] = technique
    for nom in ("DRIVE_CONTROLE_FOLDER_ID", "DRIVE_BDC_FOLDER_ID", "DRIVE_BONS_FOLDER_ID",
                "EMAIL_DESTINATAIRE", "EMAIL_COPIE_STOCK", "EMAIL_TECHNIQUE"):
        monkeypatch.setattr(cs, nom, "")
    monkeypatch.setattr(cs, "DRIVE_CONFIG_FOLDER_ID", "config")
    drive, gmail = mock.MagicMock(), mock.MagicMock()
    drive.files().list().execute.return_value = {"files": [{"id": "x"}]}

    class Telechargement:
        def __init__(self, tampon, _requete):
            self.tampon = tampon

        def next_chunk(self):
            self.tampon.write(json.dumps(cfg).encode())
            return None, True

    monkeypatch.setattr("googleapiclient.http.MediaIoBaseDownload", Telechargement)
    monkeypatch.setattr(cs, "_get_drive_service", lambda: drive)
    monkeypatch.setattr(cs, "_get_gmail_service", lambda: gmail)
    if alerte == "telephone":
        monkeypatch.setenv("TACHES", "aut_prep")
        monkeypatch.setenv("SUITE", "GitHub prend le relais.")
        assert alerte_telephone.main()
    else:
        assert alerte_r2._envoyer("sujet", "texte")
    raw = gmail.users().messages().send.call_args.kwargs["body"]["raw"]
    msg = email.message_from_bytes(base64.urlsafe_b64decode(raw))
    assert msg["To"] == attendu and msg["Cc"] is None
    assert cs.EMAIL_DESTINATAIRE == "principal@example.invalid"
