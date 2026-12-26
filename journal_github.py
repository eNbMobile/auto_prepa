#!/usr/bin/env python3
"""Journal Drive d'un run GitHub Actions terminé (journal_workflows.yml).

Reprend le log complet du run (toutes les étapes, réussies ou non) et l'ajoute
à Archives/logs_WF/<workflow>/logs_<workflow>_AAAA-MM-JJ.txt, à l'heure de
Paris. Seul l'habillage de GitHub est retiré : code et variables de chaque
étape (repliés dans le log), progression de git et de pip.

Usage : journal_github.py RUN.json JOBS.json [LOGS.zip]
        (réponses de l'API GitHub : le run, ses jobs, son archive de logs)
"""
import json
import os
import re
import sys
import time
import zipfile
from datetime import datetime
from zoneinfo import ZoneInfo

import journal_runs

ESSAIS = 3
PAUSE_S = 60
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


def main():
    with open(sys.argv[1], encoding="utf-8") as f:
        run = json.load(f)
    with open(sys.argv[2], encoding="utf-8") as f:
        jobs = json.load(f)["jobs"]
    archive = sys.argv[3] if len(sys.argv) > 3 and zipfile.is_zipfile(sys.argv[3]) else None
    workflow = os.path.basename(run["path"].split("@")[0]).rsplit(".", 1)[0]
    bloc = construire(run, jobs, archive)
    for essai in range(ESSAIS):
        if essai:
            time.sleep(PAUSE_S)
        try:
            if journal_runs.deposer_wf(journal_runs.service_drive(),
                                       os.environ["DRIVE_CONFIG_FOLDER_ID"], workflow, [bloc]):
                break
            print("Dépôt non confirmé sur Drive.")
        except Exception as e:
            print(f"Dépôt impossible sur Drive ({type(e).__name__}).")
    else:
        sys.exit("Journal du run non déposé.")
    print(f"{workflow} : {bloc.count(chr(10))} lignes ajoutées à Archives/logs_WF/{workflow}/.")


if __name__ == "__main__":
    main()
