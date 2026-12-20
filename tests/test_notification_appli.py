import json

import auto_prepa as ap


class _Rep:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _capturer(monkeypatch):
    appels = []
    monkeypatch.setattr(ap.urllib.request, "urlopen",
                        lambda req, timeout=None: appels.append(req) or _Rep())
    return appels


def test_sans_configuration_rien_n_est_envoye(monkeypatch):
    for v in ("PUSH_RELAY_URL", "PUSH_RELAY_SECRET", "PUSH_DELAY_URL", "PUSH_DELAY_SECRET"):
        monkeypatch.delenv(v, raising=False)
    appels = _capturer(monkeypatch)
    ap.notifier_appli_prepa("123")
    assert appels == []


def test_url_sans_schema_ni_chemin_completee(monkeypatch):
    monkeypatch.setenv("PUSH_RELAY_URL", "notif.exemple.workers.dev")
    monkeypatch.setenv("PUSH_RELAY_SECRET", "s3cret")
    appels = _capturer(monkeypatch)
    ap.notifier_appli_prepa("123")
    req = appels[0]
    assert req.full_url == "https://notif.exemple.workers.dev/notify"
    assert req.get_header("Authorization") == "Bearer s3cret"
    assert json.loads(req.data) == {"numero": "123"}


def test_anciens_noms_de_variables_acceptes(monkeypatch):
    monkeypatch.delenv("PUSH_RELAY_URL", raising=False)
    monkeypatch.delenv("PUSH_RELAY_SECRET", raising=False)
    monkeypatch.setenv("PUSH_DELAY_URL", "https://notif.exemple.workers.dev/notify")
    monkeypatch.setenv("PUSH_DELAY_SECRET", "s3cret")
    appels = _capturer(monkeypatch)
    ap.notifier_appli_prepa("123")
    assert appels[0].full_url == "https://notif.exemple.workers.dev/notify"


def test_echec_sans_exception(monkeypatch):
    monkeypatch.setenv("PUSH_RELAY_URL", "notif.exemple.workers.dev")
    monkeypatch.setenv("PUSH_RELAY_SECRET", "s3cret")

    def panne(*a, **k):
        raise OSError("réseau")
    monkeypatch.setattr(ap.urllib.request, "urlopen", panne)
    ap.notifier_appli_prepa("123")


def test_bon_compresse_pour_le_push(tmp_path):
    import base64
    import zlib
    chemin = tmp_path / "bon_prepa_1.txt"
    contenu = ("3256225454952;THON NATUREL 140G;2\r\n" * 150).encode()
    chemin.write_bytes(contenu)
    b64 = ap.bon_pour_push(str(chemin))
    assert zlib.decompress(base64.b64decode(b64)) == contenu
    # incompressible et trop gros : pas de bon dans le push
    import os
    chemin.write_bytes(os.urandom(4000))
    assert ap.bon_pour_push(str(chemin)) is None


def test_bon_joint_au_push(monkeypatch):
    monkeypatch.setenv("PUSH_RELAY_URL", "notif.exemple.workers.dev")
    monkeypatch.setenv("PUSH_RELAY_SECRET", "s3cret")

    class RepBon(_Rep):
        def read(self, n=-1):
            return b"OK bon"
    appels = []
    monkeypatch.setattr(ap.urllib.request, "urlopen",
                        lambda req, timeout=None: appels.append(req) or RepBon())
    assert ap.notifier_appli_prepa("123", "eJzLSM3JyQcABiwCFQ==") is True
    assert json.loads(appels[0].data) == {"numero": "123", "bon": "eJzLSM3JyQcABiwCFQ=="}
    # sans bon : comportement d'avant, rien a lire dans la reponse
    assert ap.notifier_appli_prepa("123") is False


def test_bon_en_plusieurs_messages_selon_push_bon_parties(tmp_path, monkeypatch):
    import os
    chemin = tmp_path / "bon_prepa_1.txt"
    chemin.write_bytes(os.urandom(6000))  # ~8 000 caracteres en base64
    monkeypatch.delenv("PUSH_BON_PARTIES", raising=False)
    assert ap.bon_pour_push(str(chemin)) is None
    monkeypatch.setenv("PUSH_BON_PARTIES", "3")
    assert len(ap.bon_pour_push(str(chemin))) > ap.PUSH_BON_MAX
    monkeypatch.setenv("PUSH_BON_PARTIES", "99")  # plafonne a 4
    chemin.write_bytes(os.urandom(12000))  # ~16 000 caracteres : trop gros
    assert ap.bon_pour_push(str(chemin)) is None


def test_reponse_bon_joint_en_plusieurs_messages(monkeypatch, capsys):
    monkeypatch.setenv("PUSH_RELAY_URL", "notif.exemple.workers.dev")
    monkeypatch.setenv("PUSH_RELAY_SECRET", "s3cret")

    class RepBon3(_Rep):
        def read(self, n=-1):
            return b"OK bon 3"
    monkeypatch.setattr(ap.urllib.request, "urlopen", lambda req, timeout=None: RepBon3())
    assert ap.notifier_appli_prepa("123", "x" * 9000) is True
    assert "bon joint en 3 messages" in capsys.readouterr().out


def test_stock_sans_configuration_rien_n_est_envoye(monkeypatch):
    for v in ("PUSH_RELAY_URL", "PUSH_RELAY_SECRET", "PUSH_DELAY_URL", "PUSH_DELAY_SECRET"):
        monkeypatch.delenv(v, raising=False)
    appels = _capturer(monkeypatch)
    assert ap.notifier_appli_stock() is False
    assert appels == []


def test_stock_url_sans_schema_ni_chemin_completee(monkeypatch):
    monkeypatch.setenv("PUSH_RELAY_URL", "notif.exemple.workers.dev")
    monkeypatch.setenv("PUSH_RELAY_SECRET", "s3cret")
    appels = _capturer(monkeypatch)
    assert ap.notifier_appli_stock() is True
    req = appels[0]
    assert req.full_url == "https://notif.exemple.workers.dev/notify-stock"
    assert req.get_header("Authorization") == "Bearer s3cret"


def test_stock_url_notify_remplacee_par_notify_stock(monkeypatch):
    monkeypatch.setenv("PUSH_RELAY_URL", "https://notif.exemple.workers.dev/notify")
    monkeypatch.setenv("PUSH_RELAY_SECRET", "s3cret")
    appels = _capturer(monkeypatch)
    ap.notifier_appli_stock()
    assert appels[0].full_url == "https://notif.exemple.workers.dev/notify-stock"


def test_stock_echec_sans_exception(monkeypatch):
    monkeypatch.setenv("PUSH_RELAY_URL", "notif.exemple.workers.dev")
    monkeypatch.setenv("PUSH_RELAY_SECRET", "s3cret")

    def panne(*a, **k):
        raise OSError("réseau")
    monkeypatch.setattr(ap.urllib.request, "urlopen", panne)
    assert ap.notifier_appli_stock() is False
