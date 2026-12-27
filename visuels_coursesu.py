#!/usr/bin/env python3
"""Visuels produits manquants : Courses U ou Open Food Facts → bucket R2 « visuels ».

Téléphone uniquement. À la fin de chaque commande, aut_prep appelle
demander() : les gencods du bon sont déposés dans une file
(~/.auto_prepa/visuels/) et ce script est lancé, détaché du run, qu'il ne
retarde donc jamais. Chaque soir après collecte_ean, le relais y ajoute une
tranche de tous les EAN déjà commandés (rattraper()). Pour chaque gencod sans visuel dans le
bucket, il lit la recherche coursesu.com, à défaut la fiche Open Food Facts
(base ouverte, photo de face ; aussi beauté, animaux, ménager), convertit l'image en PNG et l'envoie au worker
« gmailpush » (PUT /visuel/<gencod>.png), qui l'écrit dans R2. Un visuel déjà
présent n'est jamais remplacé.

Si la page affiche « Désolé nous n'avons rien trouvé pour … », rien n'est
téléchargé sur Courses U (les produits suggérés ne sont pas le bon produit).
Un gencod sans visuel nulle part n'est pas redemandé avant 30 jours. Les codes
au poids (2…, 02…), dont la fin varie avec le prix, sont ignorés.

Si un site refuse l'accès (403, 429, captcha), il n'est pas réessayé avant 6 h :
le script ne cherche pas à contourner le refus. Tant que c'est Open Food Facts,
la file est gardée pour le passage suivant.

Journal : ~/.auto_prepa/visuels/visuels.log, et Drive (Archives/logs_WF). Le bilan du dernier passage est
aussi repris dans le journal du run suivant (Drive, logs_BDC).
"""
import html
import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import journal_runs

ICI = os.path.dirname(os.path.abspath(__file__))
DOSSIER = os.path.expanduser("~/.auto_prepa/visuels")
URL_WORKER = os.environ.get("GMAILPUSH_URL", "https://gmailpush.coopu.workers.dev").rstrip("/")
USER_AGENT = "enbmobile-auto-prepa-telephone"
TAILLE = 400                       # px, comme les visuels déjà en place
DELAI_S = 2                        # entre deux requêtes à coursesu.com
DELAI_OFF_S = 4.5                  # Open Food Facts : 15 fiches par minute au plus
URL_OFF = "https://world.openfoodfacts.org/api/v2/product/"
AGENT_OFF = "visuels-produits/1.0"
TRANCHE = 2000                     # EAN repris chaque soir par rattraper()
PAUSE_REFUS_S = 6 * 3600
OUBLI_SANS_VISUEL_S = 30 * 86400
LOG_MAX = 1_000_000

RIEN_TROUVE = ("nous n'avons rien trouvé pour", "ces produits pourraient vous plaire")
_RE_URL = re.compile(r"https://static\.coursesu\.com/[^\s\"'<>,]*demandware[^\s\"'<>,]*")


class AccesRefuse(Exception):
    """Le site refuse l'accès (403, 429 ou captcha)."""


# ── Côté aut_prep ────────────────────────────────────────────────────────────

def gencods_du_bon(lignes):
    """Gencods (13 chiffres, sans doublon) des lignes produits d'un bon."""
    trouves = (re.match(r"(\d{13});", l) for l in lignes[1:])
    return list(dict.fromkeys(m.group(1) for m in trouves if m))


def demander(numero, lignes):
    """Met les gencods du bon en file et lance la récupération, détachée.
    Sans effet hors du téléphone ; un échec est sans conséquence sur le run."""
    if not os.environ.get("ANTICIPATION_LOCALE", "").strip():
        return  # posée par relais_telephone.py : absente sur GitHub Actions
    try:
        gencods = gencods_du_bon(lignes)
        if not gencods:
            return
        bilan = _lire_etat().get("bilan")
        if bilan:
            print(f"    Visuels Courses U, dernier passage : {bilan}")
        _mettre_en_file(gencods)
        # Sorties jamais héritées : le relais attend la fermeture de celles
        # du run pour le considérer comme terminé.
        with open(_chemin_log(), "a", encoding="utf-8") as log:
            subprocess.Popen([sys.executable, os.path.abspath(__file__)], cwd=ICI,
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                             start_new_session=True)
        print(f"    Visuels Courses U : recherche des manquants lancee (cde {numero})")
    except Exception as e:
        print(f"    Visuels Courses U non lances ({type(e).__name__})")


def rattraper(liste):
    """Met en file la tranche suivante des EAN déjà commandés (un par ligne,
    liste qui ne fait que s'allonger). Lancé par le relais après collecte_ean."""
    with open(liste, encoding="utf-8") as f:
        eans = f.read().split()
    curseur = os.path.join(DOSSIER, "rattrapage")
    try:
        with open(curseur, encoding="utf-8") as f:
            debut = int(f.read())
    except (OSError, ValueError):
        debut = 0
    tranche = eans[debut:debut + TRANCHE]
    if tranche:
        _mettre_en_file(tranche)
        with open(curseur, "w", encoding="utf-8") as f:
            f.write(str(debut + len(tranche)))
        journal(f"EAN {debut + 1} à {debut + len(tranche)} sur {len(eans)} à vérifier")


def _mettre_en_file(gencods):
    os.makedirs(DOSSIER, exist_ok=True)
    chemin = os.path.join(DOSSIER, f"{time.time_ns()}.file")
    with open(chemin + ".tmp", "w", encoding="utf-8") as f:
        f.write("\n".join(gencods))
    os.replace(chemin + ".tmp", chemin)


def _chemin_log():
    chemin = os.path.join(DOSSIER, "visuels.log")
    if os.path.exists(chemin) and os.path.getsize(chemin) > LOG_MAX:
        os.replace(chemin, chemin + ".1")
    return chemin


# ── État ─────────────────────────────────────────────────────────────────────

def _lire_etat():
    try:
        with open(os.path.join(DOSSIER, "etat.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _ecrire_etat(etat):
    chemin = os.path.join(DOSSIER, "etat.json")
    with open(chemin + ".tmp", "w", encoding="utf-8") as f:
        json.dump(etat, f)
    os.replace(chemin + ".tmp", chemin)


_TAMPON = None


def journal(msg):
    print(time.strftime("%d/%m %H:%M:%S"), msg, flush=True)
    if _TAMPON:
        _TAMPON.ecrire(msg)


# ── Bucket R2 (par le worker) ────────────────────────────────────────────────

def _worker(methode, gencod, donnees=None):
    jeton = urllib.parse.urlencode({"token": os.environ.get("GMAIL_PUSH_TOKEN", "")})
    entetes = {"User-Agent": USER_AGENT}
    if donnees is not None:
        entetes["Content-Type"] = "image/png"
    req = urllib.request.Request(f"{URL_WORKER}/visuel/{gencod}.png?{jeton}",
                                 data=donnees, method=methode, headers=entetes)
    with urllib.request.urlopen(req, timeout=30) as rep:
        return rep.status


def deja_present(gencod):
    try:
        _worker("HEAD", gencod)
        return True
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return False
        raise


# ── Courses U ────────────────────────────────────────────────────────────────

def origine_refus(entetes, corps=b""):
    """Qui refuse, d'après la réponse (diagnostic, repris dans le bilan)."""
    noms = {k.lower() for k in entetes.keys()}
    serveur = (entetes.get("Server") or "?")[:40]
    if (any("datadome" in n for n in noms) or "datadome" in serveur.lower()
            or "datadome=" in (entetes.get("Set-Cookie") or "").lower()
            or b"captcha-delivery.com" in corps):
        return "anti-robot DataDome"
    if "cf-mitigated" in noms:
        return "anti-robot Cloudflare"
    return f"origine inconnue, serveur {serveur}"


def _lire(url, agent=USER_AGENT, delai=None):
    req = urllib.request.Request(url, headers={"User-Agent": agent,
                                               "Accept-Language": "fr-FR,fr;q=0.9"})
    try:
        with urllib.request.urlopen(req, timeout=20) as rep:
            donnees = rep.read()
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            hote = urllib.parse.urlsplit(url).hostname
            raise AccesRefuse(f"HTTP {e.code} sur {hote}, "
                              f"{origine_refus(e.headers, e.read(20000))}") from None
        raise
    finally:
        time.sleep(DELAI_S if delai is None else delai)
    if b"captcha-delivery.com" in donnees:
        raise AccesRefuse("captcha, anti-robot DataDome")
    return donnees


def variantes(gencod):
    """Écritures à essayer : sans zéros de tête, tel quel, puis dernier
    chiffre à 0 (mêmes essais que l'ancien telecharger_visuels.py)."""
    court = gencod.lstrip("0") or gencod
    return list(dict.fromkeys([court, gencod, court[:-1] + "0", gencod[:-1] + "0"]))


def url_image(page):
    """URL du visuel dans une page de recherche, None si rien trouvé."""
    page = html.unescape(page).replace("’", "'").replace("\u00a0", " ")
    texte = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", page)
    texte = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", texte)).lower()
    if any(phrase in texte for phrase in RIEN_TROUVE):
        return None
    for source in re.findall(r"(?is)<img\b[^>]*>", page) + [page]:
        m = _RE_URL.search(source)
        if m:
            return re.sub(r"\b(sw|sh)=\d+", rf"\1={TAILLE}", m.group(0))
    return None


def en_png(donnees):
    from PIL import Image
    with Image.open(io.BytesIO(donnees)) as image:
        image = image.convert("RGBA")
        image.thumbnail((TAILLE, TAILLE))
        sortie = io.BytesIO()
        image.save(sortie, "PNG", optimize=True)
    return sortie.getvalue()


def telecharger(gencod):
    """PNG du produit, ou None si coursesu.com ne le connaît pas."""
    for code in variantes(gencod):
        page = _lire("https://www.coursesu.com/recherche?" + urllib.parse.urlencode({"q": code}))
        url = url_image(page.decode("utf-8", errors="replace"))
        if url:
            return en_png(_lire(url))
    return None


# ── Open Food Facts ──────────────────────────────────────────────────────────

def telecharger_off(gencod):
    """PNG de la photo de face, ou None si le produit ou sa photo manque."""
    try:
        fiche = json.loads(_lire(f"{URL_OFF}{gencod}?product_type=all&fields=code,image_front_url",
                                 AGENT_OFF, DELAI_OFF_S))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    url = (fiche.get("product") or {}).get("image_front_url")
    return en_png(_lire(url, AGENT_OFF, 0)) if url else None


SOURCES = (("coursesu.com", lambda g: telecharger(g)),
           ("Open Food Facts", lambda g: telecharger_off(g)))


def au_poids(gencod):
    return gencod.startswith(("2", "02"))


# ── Passage ──────────────────────────────────────────────────────────────────

def traiter_file():
    etat = _lire_etat()
    pauses = {s: t for s, t in etat.get("pauses", {}).items() if t > time.time()}
    derniere = SOURCES[-1][0]
    if derniere in pauses:
        journal(f"accès refusé récemment par {derniere} : passage reporté")
        return
    limite = time.time() - OUBLI_SANS_VISUEL_S
    sans_visuel = {g: t for g, t in etat.get("sans_visuel", {}).items() if t > limite}
    etat = {"sans_visuel": sans_visuel, "pauses": pauses}
    fichiers = sorted(n for n in os.listdir(DOSSIER) if n.endswith(".file"))
    gencods = {}
    for nom in fichiers:
        with open(os.path.join(DOSSIER, nom), encoding="utf-8") as f:
            gencods.update(dict.fromkeys(f.read().split()))
    if not gencods:
        return
    ajoutes = introuvables = erreurs = 0
    arret = refus = ""
    for gencod in gencods:
        if gencod in sans_visuel or au_poids(gencod):
            continue
        try:
            if deja_present(gencod):
                continue
            png = None
            for source, chercher in SOURCES:
                if source in pauses:
                    continue
                try:
                    png = chercher(gencod)
                except AccesRefuse as e:
                    pauses[source] = time.time() + PAUSE_REFUS_S
                    refus += f", acces refuse par {source} ({e})"
                    if source == derniere:
                        raise
                if png:
                    break
            if png is None:
                sans_visuel[gencod] = time.time()
                introuvables += 1
                journal(f"{gencod} : introuvable")
                continue
            _worker("PUT", gencod, png)
            ajoutes += 1
            journal(f"{gencod} : ajouté depuis {source} ({len(png) // 1024} Ko)")
        except AccesRefuse:
            arret = ", arret"
            break
        except Exception as e:
            # Sans l'URL : celle du worker porte le jeton.
            erreurs += 1
            code = f" {e.code}" if isinstance(e, urllib.error.HTTPError) else ""
            journal(f"{gencod} : erreur ({type(e).__name__}{code})")
            if erreurs >= 5:
                arret = f", arret apres 5 erreurs (derniere : {type(e).__name__}{code})"
                break
    if not arret:
        for nom in fichiers:
            os.remove(os.path.join(DOSSIER, nom))
    etat["bilan"] = (f"{time.strftime('%d/%m %H:%M')}, {ajoutes} ajoute(s), "
                     f"{introuvables} introuvable(s), {erreurs} erreur(s){refus}{arret}")
    _ecrire_etat(etat)
    journal(etat["bilan"])


def main():
    import fcntl
    os.makedirs(DOSSIER, exist_ok=True)
    # Un passage à la fois : le suivant attend puis traite ce qui reste.
    with open(os.path.join(DOSSIER, "verrou"), "a") as verrou:
        fcntl.flock(verrou, fcntl.LOCK_EX)
        global _TAMPON
        _TAMPON = journal_runs.Tampon("visuels_coursesu")
        try:
            if sys.argv[1:2] == ["--rattraper"]:
                rattraper(sys.argv[2])
            traiter_file()
        except Exception as e:
            journal(f"passage interrompu ({type(e).__name__})")
            raise
        finally:
            _TAMPON.fermer()


if __name__ == "__main__":
    main()
