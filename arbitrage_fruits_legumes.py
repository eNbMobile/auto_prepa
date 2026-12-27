#!/usr/bin/env python3
"""Arbitrage automatique des produits fruits/légumes absents de
gencod_nomenclatures.csv.

Contexte : un produit sans adresse valide (gencod_adresses.csv) ET sans
nomenclature connue (gencod_nomenclatures.csv) finit dans le rapport des
« non adressés » (adresses_inconnues.py), même quand il s'agit en réalité
d'un fruit ou d'un légume — les rayons fruits/légumes ne sont normalement
jamais adressés produit par produit (cf. RAYONS_EXCLUS), mais ça ne joue que
si la nomenclature du gencod est connue. Or chaque changement de calibre,
d'origine ou de variété sur un fruit/légume crée un nouveau gencod, absent
de gencod_nomenclatures.csv, quasi quotidiennement.

Ce module tente de classer automatiquement ces produits-là (uniquement ceux
absents de gencod_nomenclatures.csv) en fruit ou légume, à partir du
libellé seul : il faut y trouver le nom d'un fruit ou d'un légume ET un
pays d'origine (généralement en capitales en fin de libellé). Si les deux
conditions sont réunies sans ambiguïté, le gencod est ajouté à
gencod_nomenclatures.csv avec le code de nomenclature déjà utilisé pour le
rayon fruits ou légumes (cherché dans chemin_prepa_ramasse.csv). Sinon
(pays introuvable, ou fruit/légume ambigu), le produit est signalé par
email pour un arbitrage manuel — le seul destinataire est EMAIL_DESTINATAIRE
(pas de copie), pour ne pas mélanger ça avec le rapport habituel.

Un libellé qui ne contient aucun nom de fruit/légume reconnu n'est pas
concerné par ce module : il reste traité comme un « non adressé » classique.
"""
import re
import unicodedata

# ─────────────────────────────────────────────────────────────────
# Listes de reconnaissance (libellés normalisés : majuscules, sans accents)
# ─────────────────────────────────────────────────────────────────

# Phrases fruit/légume à plusieurs mots, cherchées avant les mots seuls pour
# éviter les faux positifs (ex. "POMMES DE TERRE" ne doit pas déclencher le
# mot seul "POMME", qui est un fruit).
_PHRASES_LEGUMES = (
    r"\bPOMMES?\s+DE\s+TERRE\b",
    r"\bPATATES?\s+DOUCES?\b",
    r"\bPETITS?\s+POIS\b",
    r"\bCHOUX?[\s-]FLEURS?\b",
    r"\bTOMATES?\s+CERISES?\b",
)

FRUITS_MOTS = {
    "POMME", "POMMES", "POIRE", "POIRES", "BANANE", "BANANES", "ORANGE",
    "ORANGES", "CLEMENTINE", "CLEMENTINES", "MANDARINE", "MANDARINES",
    "CITRON", "CITRONS", "PAMPLEMOUSSE", "PAMPLEMOUSSES", "KIWI", "KIWIS",
    "RAISIN", "RAISINS", "FRAISE", "FRAISES", "FRAMBOISE", "FRAMBOISES",
    "MYRTILLE", "MYRTILLES", "CERISE", "CERISES", "PECHE", "PECHES",
    "NECTARINE", "NECTARINES", "ABRICOT", "ABRICOTS", "PRUNE", "PRUNES",
    "MELON", "MELONS", "PASTEQUE", "PASTEQUES", "MANGUE", "MANGUES",
    "ANANAS", "GRENADE", "GRENADES", "FIGUE", "FIGUES", "DATTE", "DATTES",
    "LITCHI", "LITCHIS", "GOYAVE", "GOYAVES", "KAKI", "KAKIS", "COING",
    "COINGS", "MIRABELLE", "MIRABELLES", "QUETSCHE", "QUETSCHES",
    "GROSEILLE", "GROSEILLES", "CASSIS", "RHUBARBE", "AVOCAT", "AVOCATS",
    "NOIX", "PHYSALIS",
}

LEGUMES_MOTS = {
    "TOMATE", "TOMATES", "CAROTTE", "CAROTTES", "OIGNON", "OIGNONS",
    "ECHALOTE", "ECHALOTES", "AIL", "POIREAU", "POIREAUX", "CHOU", "CHOUX",
    "BROCOLI", "BROCOLIS", "SALADE", "SALADES", "LAITUE", "LAITUES",
    "ENDIVE", "ENDIVES", "CONCOMBRE", "CONCOMBRES", "COURGETTE",
    "COURGETTES", "AUBERGINE", "AUBERGINES", "POIVRON", "POIVRONS",
    "PIMENT", "PIMENTS", "HARICOT", "HARICOTS", "FEVE", "FEVES",
    "CHAMPIGNON", "CHAMPIGNONS", "NAVET", "NAVETS", "BETTERAVE",
    "BETTERAVES", "CELERI", "ARTICHAUT", "ARTICHAUTS", "EPINARD",
    "EPINARDS", "BLETTE", "BLETTES", "FENOUIL", "FENOUILS", "RADIS",
    "PANAIS", "TOPINAMBOUR", "TOPINAMBOURS", "CRESSON", "MACHE",
    "ROQUETTE", "PERSIL", "CIBOULETTE", "COURGE", "COURGES", "POTIRON",
    "POTIRONS", "BUTTERNUT", "MAIS", "ASPERGE", "ASPERGES",
}

# Libellés de poissonnerie : « pêché en Atlantique » se normalise en
# "PECHE", confondu avec le fruit. Un libellé contenant un de ces mots n'est
# pas concerné par l'arbitrage fruits/légumes.
_PHRASES_POISSONNERIE = (
    r"\bPECHEE?S?\s+(EN|AU|AUX|DANS|PAR)\b",
    r"\bFRUITS?\s+DE\s+MER\b",
)

POISSONNERIE_MOTS = {
    "POISSON", "POISSONS", "CABILLAUD", "GADUS", "MORHUA", "SAUMON",
    "TRUITE", "THON", "COLIN", "MERLU", "LIEU", "MERLAN", "SOLE", "SOLES",
    "BAR", "DORADE", "DAURADE", "MAQUEREAU", "MAQUEREAUX", "SARDINE",
    "SARDINES", "LOTTE", "LIMANDE", "PLIE", "TURBOT", "RAIE", "EGLEFIN",
    "HADDOCK", "ROUGET", "ROUGETS", "HARENG", "HARENGS", "ANCHOIS",
    "CREVETTE", "CREVETTES", "GAMBAS", "LANGOUSTINE", "LANGOUSTINES",
    "MOULE", "MOULES", "HUITRE", "HUITRES", "COQUILLE", "COQUILLES",
    "CALAMAR", "CALAMARS", "ENCORNET", "ENCORNETS", "SEICHE", "POULPE",
    "TOURTEAU", "HOMARD", "PANGA", "TILAPIA", "SURIMI", "PECHEE",
    "PECHEES", "ATLANTIQUE", "PACIFIQUE", "MEDITERRANEE",
}

# Viandes, charcuteries et plats en sauce : « Joue de porc ... sauce
# échalote » contient un mot légume mais n'est pas un fruit/légume frais.
# Un libellé contenant un de ces mots n'est pas concerné par l'arbitrage.
VIANDE_SAUCE_MOTS = {
    "VIANDE", "VIANDES", "PORC", "BOEUF", "VEAU", "AGNEAU", "MOUTON",
    "POULET", "POULE", "POULETS", "DINDE", "CANARD", "LAPIN", "CAILLE",
    "COQUELET", "PINTADE", "JAMBON", "JAMBONS", "LARDON", "LARDONS",
    "SAUCISSE", "SAUCISSES", "SAUCISSON", "CHORIZO", "MERGUEZ", "BACON",
    "JOUE", "JOUES", "STEAK", "STEAKS", "ESCALOPE", "ESCALOPES",
    "SAUCE", "SAUCES",
}

# Fromages : « Tomme de brebis au piment d'Espelette » contient un mot
# légume mais est un fromage. Un libellé contenant un de ces mots n'est pas
# concerné par l'arbitrage.
FROMAGE_MOTS = {
    "FROMAGE", "FROMAGES", "TOMME", "TOMMES", "BREBIS", "CHEVRE",
    "CAMEMBERT", "BRIE", "ROQUEFORT", "EMMENTAL", "EMMENTHAL", "COMTE",
    "BEAUFORT", "GRUYERE", "CANTAL", "SALERS", "REBLOCHON", "RACLETTE",
    "MORBIER", "MUNSTER", "MAROILLES", "MIMOLETTE", "ABONDANCE", "OSSAU",
    "IRATY", "PARMESAN", "PECORINO", "MOZZARELLA", "FETA", "GOUDA", "EDAM",
}

# Hygiène, beauté et entretien : « Shampooing ... huile d'avocat » contient
# un mot fruit mais n'est pas un fruit/légume frais. Un libellé contenant un
# de ces mots n'est pas concerné par l'arbitrage.
HYGIENE_MOTS = {
    "SHAMPOOING", "SHAMPOOINGS", "SHAMPOING", "SHAMPOINGS", "APRES",
    "CHEVEUX", "CAPILLAIRE", "MASQUE", "SOIN", "SOINS", "GEL", "DOUCHE",
    "BAIN", "SAVON", "SAVONS", "DEODORANT", "DEO", "CREME", "LAIT",
    "LOTION", "BAUME", "DENTIFRICE", "KARITE", "COSMETIQUE", "MAQUILLAGE",
    "PARFUM", "EAU", "LESSIVE", "ADOUCISSANT", "NETTOYANT", "DETERGENT",
    "LINGETTES", "LINGETTE", "VAISSELLE", "DESODORISANT", "BOUGIE",
    "GARNIER", "DOP", "ELSEVE", "PANTENE", "DOVE", "NIVEA", "PALMOLIVE",
    "TAHITI", "SANEX", "MIXA", "USHUAIA", "SCHWARZKOPF", "PETROLE", "HAHN",
}

PAYS = {
    "FRANCE", "ESPAGNE", "ITALIE", "MAROC", "PORTUGAL", "PAYS-BAS", "PAYS BAS",
    "HOLLANDE", "BELGIQUE", "ALLEMAGNE", "GRECE", "EGYPTE", "TUNISIE",
    "ALGERIE", "ISRAEL", "TURQUIE", "CHYPRE", "PEROU", "CHILI",
    "ARGENTINE", "BRESIL", "COLOMBIE", "EQUATEUR", "COSTA RICA",
    "REPUBLIQUE DOMINICAINE", "MEXIQUE", "PANAMA", "COTE D'IVOIRE",
    "COTE DIVOIRE", "CAMEROUN", "SENEGAL", "KENYA", "AFRIQUE DU SUD",
    "GHANA", "CHINE", "INDE", "THAILANDE", "VIETNAM", "ETATS-UNIS",
    "ETATS UNIS", "USA", "NOUVELLE-ZELANDE", "NOUVELLE ZELANDE",
    "AUSTRALIE", "POLOGNE", "HONGRIE", "SUISSE",
}

LETTRE_FRUIT  = "R"   # cf. adresses_inconnues.RAYONS_EXCLUS
LETTRE_LEGUME = "S"
# Libellés des codes généraux des rayons dans chemin_prepa_ramasse.csv
LIBELLE_FRUITS  = "FRUITS"
LIBELLE_LEGUMES = "LEGUMES"


def _normaliser(texte):
    """Majuscules, sans accents."""
    texte = unicodedata.normalize("NFKD", texte or "")
    texte = "".join(c for c in texte if not unicodedata.combining(c)).upper()
    return texte.replace("Œ", "OE").replace("Æ", "AE")


def classifier_fruit_legume(libelle):
    """Tente de classer un libellé en fruit ou légume.

    Retourne (categorie, raison_doute) :
    - ("fruit" | "legume", None) : classé avec confiance ;
    - (None, raison) : ressemble à un fruit/légume mais arbitrage manuel
      nécessaire (pays introuvable, ou fruit/légume ambigu) ;
    - (None, None) : libellé sans fruit/légume reconnu, non concerné par cet
      arbitrage (reste un « non adressé » classique)."""
    norm = _normaliser(libelle)

    if (any(re.search(p, norm) for p in _PHRASES_POISSONNERIE)
            or set(re.findall(r"[A-Z]+", norm)) & (POISSONNERIE_MOTS | VIANDE_SAUCE_MOTS | FROMAGE_MOTS
                                                 | HYGIENE_MOTS)):
        return None, None

    est_legume_phrase = any(re.search(p, norm) for p in _PHRASES_LEGUMES)
    sans_phrases = norm
    for p in _PHRASES_LEGUMES:
        sans_phrases = re.sub(p, " ", sans_phrases)
    mots = set(re.findall(r"[A-Z]+", sans_phrases))

    est_fruit  = bool(mots & FRUITS_MOTS)
    est_legume = est_legume_phrase or bool(mots & LEGUMES_MOTS)

    if not est_fruit and not est_legume:
        return None, None
    if est_fruit and est_legume:
        return None, "fruit ou légume ambigu dans le libellé"

    pays_trouve = any(re.search(rf"\b{re.escape(p)}\b", norm) for p in PAYS)
    if not pays_trouve:
        return None, "pays d'origine introuvable dans le libellé"

    return ("fruit" if est_fruit else "legume"), None


def code_nomenclature_rayon(contenu_chemin_ramasse, lettre, libelle_general=None):
    """Cherche dans chemin_prepa_ramasse.csv ('clé;libellé_rayon;lettre',
    cf. controle_stocks.charger_ordre_chemin_prepa) un code de nomenclature
    (clé numérique) déjà routé vers le rayon `lettre` : celui dont le libellé
    est `libelle_general` s'il existe (ex. "FRUITS", plutôt que "POMELOS" qui
    est listé avant), sinon le premier du rayon. Retourne ce code (à
    réutiliser pour un nouveau gencod du même rayon), ou None."""
    premier = None
    for ligne in (contenu_chemin_ramasse or "").splitlines():
        champs = ligne.strip().split(";")
        if len(champs) >= 3 and champs[0].isdigit() and champs[2].strip() == lettre:
            if libelle_general and champs[1].strip() == libelle_general:
                return champs[0].strip()
            premier = premier or champs[0].strip()
    return premier


def arbitrer(produits, nomenclatures):
    """produits : {gencod: {"libelle": ..., ...}} (sortie de
    adresses_inconnues.regrouper). nomenclatures : {gencod: code} déjà connu
    (gencod_nomenclatures.csv).

    Retourne (ajouts, doutes, restants) :
    - ajouts : [(gencod, libelle, "fruit"|"legume")] classés avec confiance ;
    - doutes : [(gencod, libelle, raison)] à arbitrer à la main ;
    - restants : produits non concernés (déjà nomenclaturés, ou libellé sans
      fruit/légume reconnu) — à traiter comme avant."""
    ajouts, doutes, restants = [], [], {}
    for gencod, info in produits.items():
        if gencod in nomenclatures:
            restants[gencod] = info
            continue
        categorie, raison = classifier_fruit_legume(info["libelle"])
        if categorie:
            ajouts.append((gencod, info["libelle"], categorie))
        elif raison:
            doutes.append((gencod, info["libelle"], raison))
        else:
            restants[gencod] = info
    return ajouts, doutes, restants


def zones_immediates(produits, nomenclatures, contenu_chemin_ramasse):
    """Pendant le run d'auto_prepa : produits non adressés d'un bon
    ([(gencod, libelle, adresse)], cf. adresses_inconnues.
    extraire_produits_non_adresses) qui sont des fruits/légumes classés avec
    confiance et sans nomenclature connue (`nomenclatures` : ensemble ou
    dict de gencods normalisés sur 13 chiffres).

    Retourne [(gencod, libelle, code_nomenclature)] : le code du rayon fruits
    (R) ou légumes (S) lu dans chemin_prepa_ramasse.csv. Les cas douteux ne
    sont pas retenus (ils restent pour l'arbitrage du soir)."""
    code = {"fruit": code_nomenclature_rayon(contenu_chemin_ramasse, LETTRE_FRUIT, LIBELLE_FRUITS),
            "legume": code_nomenclature_rayon(contenu_chemin_ramasse, LETTRE_LEGUME, LIBELLE_LEGUMES)}
    zones, vus = [], set()
    for gencod, libelle, _ in produits:
        cle = gencod.lstrip("0").zfill(13) if gencod.isdigit() else gencod
        if cle in vus or cle in nomenclatures:
            continue
        vus.add(cle)
        categorie, _raison = classifier_fruit_legume(libelle)
        if categorie and code[categorie]:
            zones.append((gencod, libelle, code[categorie]))
    return zones


def ajouter_nomenclatures(cs, ajouts):
    """Ajoute à gencod_nomenclatures.csv (Drive, via controle_stocks `cs`)
    une ligne par produit résolu dans `ajouts` ([(gencod, libelle,
    categorie)]). Les produits dont le code de nomenclature du rayon est
    introuvable (chemin_prepa_ramasse.csv mal configuré) sont renvoyés pour
    arbitrage manuel plutôt que silencieusement ignorés.

    Retourne la liste des (gencod, libelle, raison) à ajouter aux doutes."""
    if not ajouts:
        return []
    contenu_chemin = cs._lire_config_drive("chemin_prepa_ramasse.csv") or ""
    code_fruit  = code_nomenclature_rayon(contenu_chemin, LETTRE_FRUIT, LIBELLE_FRUITS)
    code_legume = code_nomenclature_rayon(contenu_chemin, LETTRE_LEGUME, LIBELLE_LEGUMES)

    a_ecrire, reportes = [], []
    for gencod, libelle, categorie in ajouts:
        code = code_fruit if categorie == "fruit" else code_legume
        if not code:
            reportes.append((gencod, libelle,
                             f"code de nomenclature {categorie} introuvable "
                             f"dans chemin_prepa_ramasse.csv"))
            continue
        a_ecrire.append((gencod, libelle, code))

    if a_ecrire:
        lignes = [f"{gencod};{code}" for gencod, _, code in a_ecrire]
        if cs.ajouter_lignes_config_drive("gencod_nomenclatures.csv", lignes):
            print(f"  {len(lignes)} produit(s) fruit/légume ajouté(s) à "
                  f"gencod_nomenclatures.csv.")
        else:
            print("  Échec de l'ajout à gencod_nomenclatures.csv.")
            reportes.extend((gencod, libelle, "écriture gencod_nomenclatures.csv échouée")
                            for gencod, libelle, _ in a_ecrire)
    return reportes


def envoyer_email_doute(gmail_svc, destinataire, doutes):
    """Envoie, au seul destinataire `destinataire` (pas de copie), un email
    listant les produits fruit/légume dont la catégorie n'a pas pu être
    déterminée automatiquement, pour arbitrage manuel dans
    gencod_nomenclatures.csv. Ne fait rien si `doutes` est vide."""
    import base64
    from email.mime.text import MIMEText

    # Un même gencod peut revenir sur plusieurs jours du rapport : une
    # seule ligne par produit dans l'email.
    vus = set()
    doutes = [d for d in doutes if not (d[0] in vus or vus.add(d[0]))]
    if not doutes:
        return
    n = len(doutes)
    lignes = "\n".join(f"- {gencod} ; {libelle} ({raison})"
                       for gencod, libelle, raison in doutes)
    corps = (
        f"Bonjour,\n\n{n} produit{'s' if n > 1 else ''} ressemble"
        f"{'nt' if n > 1 else ''} à un fruit ou un légume mais n'"
        f"{'ont' if n > 1 else 'a'} pas pu être classé automatiquement "
        f"(fruit ou légume) dans gencod_nomenclatures.csv :\n\n{lignes}\n\n"
        f"Merci de les arbitrer à la main (ajouter le gencod dans "
        f"gencod_nomenclatures.csv avec le code de nomenclature fruit ou "
        f"légume approprié).\n"
    )
    msg = MIMEText(corps, "plain", "utf-8")
    msg["To"] = destinataire
    msg["Subject"] = (f"Arbitrage fruits/légumes — {n} produit{'s' if n > 1 else ''} "
                      f"à traiter")
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    gmail_svc.users().messages().send(userId="me", body={"raw": raw}).execute()
