#!/usr/bin/env python3
"""Journal Drive des runs GitHub Actions terminés (journal_workflows.yml).

Une fois par jour, prend tous les runs terminés depuis le dernier passage
réussi, quel que soit leur workflow. Le log complet de chaque run (toutes les
étapes, réussies ou non) est ajouté à Archives/logs_WF/<workflow>/logs_<workflow>_AAAA-MM-JJ.txt, à l'heure de
Paris. Seul l'habillage de GitHub est retiré : code et variables de chaque
étape (repliés dans le log), progression de git et de pip.

Un passage en échec est repris en entier par le suivant : les runs déjà
déposés sont reconnus par journal_runs et ne sont pas écrits deux fois.

Variables : GH_TOKEN, GITHUB_REPOSITORY, GITHUB_RUN_ID, GOOGLE_TOKEN_JSON,
            DRIVE_CONFIG_FOLDER_ID.
"""
import io
import json
import os
import re
import subprocess
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import journal_runs

ESSAIS = 3
PAUSE_S = 60
WORKFLOW = "journal_workflows.yml"
MARGE = timedelta(days=2)      # run créé avant le passage précédent, terminé après
_TZ = ZoneInfo("Europe/Paris")
_RE_LIGNE = re.compile(r"^\ufeff?(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.\d+)?Z ?(.*)$")
_RE_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_RE_HABILLAGE = re.compile(
    r"\s*(\[command\]|Collecting |Downloading |Using cached |Requirement already satisfied"
    r"|remote: |Receiving objects|Resolving deltas|::add-mask::)")


def _paris(texte):
    utc = datetime.strptime(texte[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=ZoneInfo("UTC"))
    return utc.astimezone(_TZ).strftime("%Y-%m-%d %H:%M:%S")


def lignes_job(texte):
    """[(heure de Paris, texte)] : chaque groupe replié (##[group]) est réduit
    à son titre."""
    lignes, heure, dans_groupe = [], None, False
    for brut in texte.splitlines():
        m = _RE_LIGNE.match(brut)
        if m:
            heure, contenu = _paris(m.group(1)), m.group(2)
        else:
            contenu = brut
        contenu = _RE_ANSI.sub("", contenu).rstrip()
        if contenu.startswith("##[group]"):
            dans_groupe = True
            contenu = "▶ " + contenu.removeprefix("##[group]")
        elif contenu.startswith("##[endgroup]"):
            dans_groupe = False
            continue
        elif dans_groupe and not contenu.startswith("##["):
            continue
        if heure and contenu.strip() and not _RE_HABILLAGE.match(contenu):
            lignes.append((heure, contenu))
    return lignes


def construire(run, jobs, archive=None):
    """Bloc de journal du run."""
    sortie = [(_paris(run["created_at"]),
               f"début du run {run['id']} ({run['event']}, essai {run.get('run_attempt', 1)})")]
    if archive:
        with zipfile.ZipFile(archive) as z:
            # À la racine : un fichier par job, « 0_nom.txt ».
            for nom in sorted(n for n in z.namelist() if "/" not in n):
                job = re.sub(r"^-?\d+_|\.txt$", "", nom)
                texte = z.read(nom).decode("utf-8", errors="replace")
                sortie += [(h, f"[{job}] {t}") for h, t in lignes_job(texte)]
    else:
        sortie.append((_paris(run["updated_at"]), "log du run indisponible"))
    fin = _paris(run["updated_at"])
    for job in jobs:
        for etape in job.get("steps") or []:
            if etape.get("conclusion") not in ("success", "skipped"):
                sortie.append((fin, f"[{job['name']}] étape « {etape['name']} » : {etape.get('conclusion')}"))
        sortie.append((fin, f"[{job['name']}] {job.get('conclusion')}"))
    sortie.append((fin, f"fin du run : {run.get('conclusion')} — {run.get('html_url', '')}"))
    return "".join(f"{h} | GH | {t}\n" for h, t in sortie)


def api(chemin):
    """Réponse brute de l'API GitHub, avec deux nouveaux essais."""
    for essai in range(3):
        if essai:
            time.sleep(5 * essai)
        r = subprocess.run(["gh", "api", chemin], capture_output=True)
        if r.returncode == 0:
            return r.stdout
    raise RuntimeError("API GitHub en échec")


def _date(texte):
    return datetime.fromisoformat(texte.replace("Z", "+00:00"))


def runs_termines(depot, debut, fin):
    """Runs (hors journal) dont la dernière mise à jour est après debut, créés
    avant fin. Recherche jour par jour : GitHub rend 1 000 runs au plus."""
    runs, jour = {}, debut - MARGE
    while jour < fin:
        suivant = min(jour + timedelta(days=1), fin)
        page = 1
        while True:
            lot = json.loads(api(
                f"repos/{depot}/actions/runs?per_page=100&page={page}"
                f"&created={jour:%Y-%m-%dT%H:%M:%SZ}..{suivant:%Y-%m-%dT%H:%M:%SZ}"))["workflow_runs"]
            for run in lot:
                if (run["status"] == "completed" and _date(run["updated_at"]) >= debut
                        and os.path.basename(run["path"].split("@")[0]) != WORKFLOW):
                    runs[run["id"]] = run
            if len(lot) < 100:
                break
            page += 1
        jour = suivant
    return list(runs.values())


def bloc_du_run(depot, run, debut, fin):
    """(workflow, bloc) du run, ou None s'il ne s'est pas terminé dans
    [debut, fin[ (updated_at change aussi longtemps après la fin du run)."""
    base = f"repos/{depot}/actions/runs/{run['id']}"
    jobs = json.loads(api(f"{base}/jobs?per_page=100"))["jobs"]
    termine = max([_date(j["completed_at"]) for j in jobs if j.get("completed_at")]
                  or [_date(run["updated_at"])])
    if not debut <= termine < fin:
        return None
    try:
        archive = io.BytesIO(api(f"{base}/logs"))
        archive = archive if zipfile.is_zipfile(archive) else None
    except RuntimeError:
        archive = None         # run annulé avant de démarrer
    workflow = os.path.basename(run["path"].split("@")[0]).rsplit(".", 1)[0]
    return workflow, construire(run, jobs, archive)


def deposer(workflow, blocs):
    for essai in range(ESSAIS):
        if essai:
            time.sleep(PAUSE_S)
        try:
            if journal_runs.deposer_wf(journal_runs.service_drive(),
                                       os.environ["DRIVE_CONFIG_FOLDER_ID"], workflow, blocs):
                return True
            print("Dépôt non confirmé sur Drive.")
        except Exception as e:
            print(f"Dépôt impossible sur Drive ({type(e).__name__}).")
    return False


def main():
    depot = os.environ["GITHUB_REPOSITORY"]
    # Bornes : création du dernier passage réussi → création de celui-ci.
    fin = _date(json.loads(api(f"repos/{depot}/actions/runs/{os.environ['GITHUB_RUN_ID']}"))["created_at"])
    precedents = json.loads(api(
        f"repos/{depot}/actions/workflows/{WORKFLOW}/runs?status=success&per_page=1"))["workflow_runs"]
    debut = _date(precedents[0]["created_at"]) if precedents else fin - timedelta(days=1)

    runs = runs_termines(depot, debut, fin)
    with ThreadPoolExecutor(8) as pool:
        resultats = [r for r in pool.map(lambda r: bloc_du_run(depot, r, debut, fin), runs) if r]
    groupes = {}
    for workflow, bloc in sorted(resultats, key=lambda r: r[1][:19]):
        groupes.setdefault((workflow, bloc[:10]), []).append(bloc)
    echecs = 0
    for (workflow, jour), blocs in groupes.items():
        if deposer(workflow, blocs):
            print(f"{workflow} ({jour}) : {len(blocs)} run(s) ajouté(s) à Archives/logs_WF/{workflow}/.")
        else:
            echecs += 1
            print(f"{workflow} ({jour}) : journal non déposé.")
    print(f"{len(resultats)} run(s) terminé(s) depuis le dernier passage.")
    if echecs:
        sys.exit("Journal incomplet : repris au prochain passage.")


if __name__ == "__main__":
    main()
