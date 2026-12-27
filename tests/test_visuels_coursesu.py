import io
import json
import urllib.error

import pytest
from PIL import Image

import visuels_coursesu as vc

IMG = "https://static.coursesu.com/dw/image/v2/X/on/demandware.static/a.jpg"
PAGE = f'<img src="/logo.svg"><img src="{IMG}?sw=200&amp;sh=200&amp;sm=fit">'
G1, G2 = "3000000000001", "3000000000002"


@pytest.fixture(autouse=True)
def _dossier(monkeypatch, tmp_path):
    monkeypatch.setattr(vc, "DOSSIER", str(tmp_path))
    monkeypatch.setattr(vc, "DELAI_S", 0)
    monkeypatch.setattr(vc, "DELAI_OFF_S", 0)


def _file(tmp_path, *gencods):
    (tmp_path / "1.file").write_text("\n".join(gencods))


def _bucket(monkeypatch, presents):
    def worker(methode, gencod, donnees=None):
        if methode == "PUT":
            presents[gencod] = donnees
        elif gencod not in presents:
            raise urllib.error.HTTPError("u", 404, "", {}, None)
        return 200
    monkeypatch.setattr(vc, "_worker", worker)
    return presents


def test_gencods_du_bon():
    assert vc.gencods_du_bon(["entete,1", f"{G1};A;1", "ligne libre", f"{G2};B", f"{G1};A"]) == [G1, G2]


def test_url_image():
    assert vc.url_image(PAGE) == IMG + "?sw=400&sh=400&sm=fit"
    assert vc.url_image("<img src='/logo.svg'>") is None


@pytest.mark.parametrize("apostrophe", ["'", "’", "&#39;", "&rsquo;"])
def test_rien_trouve_ignore_les_suggestions(apostrophe):
    page = f"<p>Désolé nous n{apostrophe}avons\n rien <b>trouvé</b> pour « 3 »</p>{PAGE}"
    assert vc.url_image(page) is None


def test_message_dans_un_script_ne_compte_pas():
    assert vc.url_image("<script>var m=\"nous n'avons rien trouvé pour\"</script>" + PAGE)


def test_variantes():
    assert vc.variantes("0000000012345") == ["12345", "0000000012345", "12340", "0000000012340"]
    assert vc.variantes("3000000000010") == ["3000000000010"]


def test_rien_hors_du_telephone(monkeypatch, tmp_path):
    monkeypatch.delenv("ANTICIPATION_LOCALE", raising=False)
    monkeypatch.setattr(vc.subprocess, "Popen", lambda *a, **k: pytest.fail("lancé"))
    vc.demander("123", ["e", f"{G1};A"])
    assert list(tmp_path.iterdir()) == []


def test_lance_sur_le_telephone_detache(monkeypatch, tmp_path):
    monkeypatch.setenv("ANTICIPATION_LOCALE", "x")
    lances = []
    monkeypatch.setattr(vc.subprocess, "Popen", lambda cmd, **k: lances.append(k))
    vc.demander("123", ["e", f"{G1};A"])
    assert [p.read_text() for p in tmp_path.glob("*.file")] == [G1]
    assert lances[0]["start_new_session"] and lances[0]["stdout"] is not None


def test_un_echec_ne_touche_pas_le_run(monkeypatch):
    monkeypatch.setenv("ANTICIPATION_LOCALE", "x")
    monkeypatch.setattr(vc.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(OSError()))
    vc.demander("123", ["e", f"{G1};A"])


def test_ajoute_seulement_les_manquants_en_png(monkeypatch, tmp_path):
    bucket = _bucket(monkeypatch, {G1: b"ancien"})
    jpg = io.BytesIO()
    Image.new("RGB", (800, 600)).save(jpg, "JPEG")
    monkeypatch.setattr(vc, "_lire", lambda url, *a: jpg.getvalue() if "static." in url else PAGE.encode())
    _file(tmp_path, G1, G2)
    vc.traiter_file()
    assert bucket[G1] == b"ancien"
    image = Image.open(io.BytesIO(bucket[G2]))
    assert image.format == "PNG" and image.size == (400, 300)
    assert not list(tmp_path.glob("*.file"))


def test_introuvable_pas_redemande(monkeypatch, tmp_path):
    bucket = _bucket(monkeypatch, {})
    appels = []
    monkeypatch.setattr(vc, "_lire", lambda url, *a: appels.append(url) or (
        b'{"status": 0}' if "openfoodfacts" in url else b"nous n'avons rien trouv\xc3\xa9 pour"))
    for _ in range(2):
        _file(tmp_path, G1)
        vc.traiter_file()
    assert len(appels) == len(vc.variantes(G1)) + 1 and bucket == {}


def _jpg():
    b = io.BytesIO()
    Image.new("RGB", (300, 400)).save(b, "JPEG")
    return b.getvalue()


def _sites(monkeypatch, off):
    """coursesu.com refuse toujours ; off(url) répond pour Open Food Facts."""
    appels = []

    def ouvrir(req, timeout):
        appels.append(req.full_url)
        if "coursesu" in req.full_url:
            raise urllib.error.HTTPError(req.full_url, 403, "", {"X-DataDome": "protected"}, io.BytesIO(b""))
        return io.BytesIO(off(req.full_url))
    monkeypatch.setattr(vc.urllib.request, "urlopen", ouvrir)
    return appels


def test_coursesu_refuse_open_food_facts_prend_le_relais(monkeypatch, tmp_path):
    bucket = _bucket(monkeypatch, {})
    fiche = {"product": {"image_front_url": "https://images.openfoodfacts.org/f.400.jpg"}}
    appels = _sites(monkeypatch, lambda u: _jpg() if u.endswith(".jpg") else
                    json.dumps(fiche if G1 in u else {"product": {}}).encode())
    _file(tmp_path, G1, G2)
    vc.traiter_file()
    assert list(bucket) == [G1] and Image.open(io.BytesIO(bucket[G1])).size == (300, 400)
    assert sum("coursesu" in u for u in appels) == 1          # en pause ensuite
    etat = json.loads((tmp_path / "etat.json").read_text())
    assert list(etat["sans_visuel"]) == [G2] and "anti-robot DataDome" in etat["bilan"]
    assert not list(tmp_path.glob("*.file"))


def test_open_food_facts_refuse_file_gardee(monkeypatch, tmp_path):
    _bucket(monkeypatch, {})

    def refus(url):
        raise urllib.error.HTTPError(url, 429, "", {}, io.BytesIO(b""))
    appels = _sites(monkeypatch, refus)
    _file(tmp_path, G1, G2)
    vc.traiter_file()
    vc.traiter_file()
    assert len(appels) == 2 and list(tmp_path.glob("*.file"))
    assert json.loads((tmp_path / "etat.json").read_text())["sans_visuel"] == {}


def test_produit_inconnu_d_open_food_facts(monkeypatch):
    def absent(url):
        raise urllib.error.HTTPError(url, 404, "", {}, io.BytesIO(b""))
    _sites(monkeypatch, absent)
    assert vc.telecharger_off(G1) is None


def test_codes_au_poids_ignores(monkeypatch, tmp_path):
    monkeypatch.setattr(vc, "_worker", lambda *a: pytest.fail("demandé"))
    _file(tmp_path, "2204307038836", "0207145109944")
    vc.traiter_file()


def test_rattrapage_par_tranches(monkeypatch, tmp_path):
    monkeypatch.setattr(vc, "TRANCHE", 2)
    liste = tmp_path / "eans.txt"
    for eans in ("a b c", "a b c", "a b c", "a b c d"):
        liste.write_text(eans)
        vc.rattraper(str(liste))
    files = [p.read_text().split() for p in sorted(tmp_path.glob("*.file"))]
    assert files == [["a", "b"], ["c"], ["d"]]


def test_origine_refus():
    assert vc.origine_refus({}, b"https://geo.captcha-delivery.com/") == "anti-robot DataDome"
    assert vc.origine_refus({"CF-Mitigated": "challenge"}) == "anti-robot Cloudflare"
    assert vc.origine_refus({"Server": "nginx"}) == "origine inconnue, serveur nginx"
