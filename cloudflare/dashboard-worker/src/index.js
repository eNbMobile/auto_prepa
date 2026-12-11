const REPO_OWNER = 'eNbMobile';
const REPO_NAME = 'auto_prepa';
const REF = 'main';

const ACTIONS_URL = `https://github.com/${REPO_OWNER}/${REPO_NAME}/actions/workflows`;

/* ------------------------------------------------------------------ dates */

/** {y, m, d} de la date du jour à Paris, indépendamment du fuseau du serveur. */
function parisYMD(date) {
  const fmt = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Europe/Paris',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  });
  const parts = fmt.formatToParts(date);
  const get = (type) => +parts.find((p) => p.type === type).value;
  return { y: get('year'), m: get('month'), d: get('day') };
}

function formatDDMMYYYY(y, m, d) {
  return `${String(d).padStart(2, '0')}/${String(m).padStart(2, '0')}/${y}`;
}

/** Valide un texte "JJ/MM/AAAA" et vérifie qu'il s'agit bien d'une date réelle. */
function parseDDMMYYYY(text) {
  const m = /^(\d{2})\/(\d{2})\/(\d{4})$/.exec(String(text || '').trim());
  if (!m) return null;
  const [, dd, mm, yyyy] = m;
  const check = new Date(Date.UTC(+yyyy, +mm - 1, +dd));
  if (
    check.getUTCFullYear() !== +yyyy ||
    check.getUTCMonth() !== +mm - 1 ||
    check.getUTCDate() !== +dd
  ) {
    return null;
  }
  return `${dd}/${mm}/${yyyy}`;
}

/** Date de Paris décalée de `offset` jours, au format JJ/MM/AAAA. */
function parisDateShifted(offset) {
  const { y, m, d } = parisYMD(new Date());
  const dateObj = new Date(Date.UTC(y, m - 1, d));
  dateObj.setUTCDate(dateObj.getUTCDate() + offset);
  return formatDDMMYYYY(dateObj.getUTCFullYear(), dateObj.getUTCMonth() + 1, dateObj.getUTCDate());
}

const DAY_OFFSETS = {
  avant_hier: -2,
  hier: -1,
  jour: 0,
  demain: 1,
};

/**
 * Traduit un choix de menu en date JJ/MM/AAAA.
 * Renvoie null pour "auto" (on laisse alors le workflow décider lui-même).
 */
function resolveDate(mode, customDate, allowedModes) {
  if (!allowedModes.includes(mode)) throw new Error('Choix de date invalide.');
  if (mode === 'auto') return null;
  if (mode === 'date') {
    const parsed = parseDDMMYYYY(customDate);
    if (!parsed) throw new Error('Date invalide (format attendu JJ/MM/AAAA).');
    return parsed;
  }
  return parisDateShifted(DAY_OFFSETS[mode]);
}

/* -------------------------------------------------------------- workflows */

const WORKFLOWS = {
  controle_stocks: {
    file: 'controle_stocks.yml',
    label: 'Contrôle Stocks',
    buildInputs(params) {
      const jours = /^[1-7]$/.test(String(params.jours || '')) ? String(params.jours) : '1';
      const date = resolveDate(params.mode || 'auto', params.date, [
        'auto',
        'jour',
        'hier',
        'avant_hier',
        'date',
      ]);
      const inputs = { jours };
      if (date) inputs.date = date;
      const detail = date
        ? `${jours} jour(s) cumulé(s), dernier jour de ventes le ${date}`
        : `${jours} jour(s) cumulé(s), dernier jour de ventes automatique`;
      return { inputs, detail };
    },
  },

  anticipation: {
    file: 'anticipation_commandes.yml',
    label: 'Anticipation Commandes',
    buildInputs(params) {
      const date = resolveDate(params.mode || 'jour', params.date, ['jour', 'demain', 'date']);
      return { inputs: { date }, detail: `commandes du ${date}` };
    },
  },

  generer_ventes: {
    file: 'generer_ventes.yml',
    label: 'Générer Ventes',
    buildInputs(params) {
      const date = resolveDate(params.mode || 'jour', params.date, [
        'jour',
        'hier',
        'avant_hier',
        'date',
      ]);
      return { inputs: { date }, detail: `ventes du ${date}` };
    },
  },

  cumul_controle_stocks: {
    file: 'cumul_controle_stocks.yml',
    label: 'Cumul Contrôle Stocks',
    buildInputs(params) {
      const debut = parseDDMMYYYY(params.date_debut);
      if (!debut) throw new Error('Date de début invalide (format attendu JJ/MM/AAAA).');
      const fin = parseDDMMYYYY(params.date_fin);
      if (!fin) throw new Error('Date de fin invalide (format attendu JJ/MM/AAAA).');
      const [dJ, dM, dA] = debut.split('/').map(Number);
      const [fJ, fM, fA] = fin.split('/').map(Number);
      if (Date.UTC(fA, fM - 1, fJ) < Date.UTC(dA, dM - 1, dJ)) {
        throw new Error('La date de fin est antérieure à la date de début.');
      }
      return { inputs: { date_debut: debut, date_fin: fin }, detail: `du ${debut} au ${fin}` };
    },
  },

  calculer_stocks_insuffisants: {
    file: 'calculer_stocks_insuffisants.yml',
    label: 'Calculer Stocks Insuffisants',
    buildInputs(params) {
      const j1 = String(params.j1 || '').trim() || 'j1.xlsx';
      if (/['\\]/.test(j1)) throw new Error('Nom de fichier J1 invalide.');
      const seuil = String(params.seuil || '').trim() || '2';
      if (!/^\d{1,3}$/.test(seuil)) throw new Error('Seuil invalide (nombre entier attendu).');
      if ((params.mode || 'auto') !== 'dates') {
        // Mode par défaut : le script prend aujourd'hui + toutes les commandes futures (J+7, heure de Paris).
        return {
          inputs: { dates: '', j1, seuil },
          detail: `${j1} moins les commandes d'aujourd'hui et futures (jusqu'à J+7), seuil ${seuil}`,
        };
      }
      const morceaux = String(params.dates || '').split(/[\s,;]+/).filter(Boolean);
      if (!morceaux.length) throw new Error('Saisis au moins un jour de ventes (JJ/MM/AAAA).');
      const dates = [];
      for (const m of morceaux) {
        const d = parseDDMMYYYY(m);
        if (!d) throw new Error(`Date invalide : ${m} (format attendu JJ/MM/AAAA).`);
        if (!dates.includes(d)) dates.push(d);
      }
      return {
        inputs: { dates: dates.join(' '), j1, seuil },
        detail: `${j1} moins les ventes du ${dates.join(', ')}, seuil ${seuil}`,
      };
    },
  },

  manquants: {
    file: 'manquants.yml',
    label: 'Manquants',
    buildInputs(params) {
      const date = resolveDate(params.mode || 'jour', params.date, ['jour', 'hier', 'date']);
      return { inputs: { date }, detail: `manquants du ${date}` };
    },
  },

  deplacer_commandes: {
    file: 'deplacer_commandes.yml',
    label: 'Déplacer commandes',
    buildInputs(params) {
      const numeros = (String(params.numeros || '').match(/\d{6,}/g) || []).filter(
        (n, i, tous) => tous.indexOf(n) === i
      );
      if (!numeros.length) {
        throw new Error('Saisis au moins un numéro de commande (6 chiffres minimum).');
      }
      // Valeurs exactes des options du choix "jour" de deplacer_commandes.yml.
      const JOURS = {
        lendemain: 'lendemain de la commande',
        jour: "aujourd'hui",
        demain: 'demain',
        apres_demain: 'après-demain',
      };
      const mode = params.mode || 'lendemain';
      const inputs = { numeros: numeros.join(' '), jour: JOURS.lendemain, date: '' };
      const forcer = params.forcer === 'on' || params.forcer === 'true';
      const supprimer = params.supprimer === 'on' || params.supprimer === 'true';
      inputs.forcer = forcer ? 'true' : 'false';
      inputs.supprimer = supprimer ? 'true' : 'false';
      const quand = forcer ? 'tout de suite' : 'ce soir (22h)';
      if (supprimer) {
        // Suppression : jour / date cible ignorés.
        return { inputs, detail: `suppression de la/des commande(s) ${inputs.numeros}, ${quand}` };
      }
      let cible;
      if (mode === 'date') {
        const texte = String(params.date || '').trim();
        const complete = parseDDMMYYYY(texte);
        const courte = /^(\d{2})\/(\d{2})$/.exec(texte);
        if (!complete && !(courte && parseDDMMYYYY(`${texte}/2024`))) {
          throw new Error('Date invalide (format attendu JJ/MM/AAAA ou JJ/MM).');
        }
        inputs.date = complete || texte;
        cible = `le ${inputs.date}`;
      } else if (JOURS[mode]) {
        inputs.jour = JOURS[mode];
        cible = mode === 'lendemain' ? 'le lendemain de chaque commande' : inputs.jour;
      } else {
        throw new Error('Choix de jour invalide.');
      }
      return { inputs, detail: `commande(s) ${inputs.numeros} vers ${cible}, ${quand}` };
    },
  },
};

/**
 * Workflows masqués sur ce déploiement (variable MASQUER de wrangler.toml,
 * clés de WORKFLOWS séparées par des virgules) : le worker "wf2" réutilise ce
 * code sans la carte "Générer Ventes".
 */
function hiddenWorkflows(env) {
  return new Set(
    String((env && env.MASQUER) || '')
      .split(',')
      .map((k) => k.trim())
      .filter(Boolean)
  );
}

async function dispatchWorkflow(workflow, inputs, token) {
  const response = await fetch(
    `https://api.github.com/repos/${REPO_OWNER}/${REPO_NAME}/actions/workflows/${workflow.file}/dispatches`,
    {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
        'User-Agent': 'enbmobile-trigger-worker',
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ ref: REF, inputs }),
    }
  );

  if (response.status === 204) return null;

  const errorBody = await response.text();
  console.log(`dispatch ${workflow.file} failed: HTTP ${response.status} - ${errorBody}`);
  return response.status;
}

function json(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'content-type': 'application/json; charset=utf-8' },
  });
}

/* ------------------------------------------------------------------- page */

const PAGE = `<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Tableau de bord</title>
<style>
  :root {
    color-scheme: light dark;
    --bg: #f6f7f9;
    --card: #ffffff;
    --border: #d8dde3;
    --text: #1f2328;
    --muted: #5b6672;
    --accent: #1f6feb;
    --ok: #1a7f37;
    --ko: #cf222e;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --bg: #14171c;
      --card: #1c2027;
      --border: #2c333c;
      --text: #e8eaed;
      --muted: #9aa4b0;
      --accent: #4c8dff;
      --ok: #3fb950;
      --ko: #f85149;
    }
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    padding: 24px 16px 48px;
    font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
    background: var(--bg);
    color: var(--text);
  }
  .wrap { max-width: 760px; margin: 0 auto; }
  header { text-align: center; margin-bottom: 28px; }
  h1 { font-size: 1.6rem; margin: 0 0 6px; }
  header p { margin: 0; color: var(--muted); font-size: 0.95rem; }
  .cards { display: grid; gap: 18px; }
  .card {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 18px 18px 16px;
  }
  .card h2 { font-size: 1.15rem; margin: 0 0 4px; }
  .card .hint { margin: 0 0 14px; color: var(--muted); font-size: 0.88rem; }
  .fields { display: flex; flex-wrap: wrap; gap: 12px; align-items: flex-end; }
  label { display: block; font-size: 0.82rem; color: var(--muted); margin-bottom: 4px; }
  select, input[type=text] {
    font: inherit;
    padding: 8px 10px;
    border-radius: 8px;
    border: 1px solid var(--border);
    background: var(--bg);
    color: var(--text);
    min-width: 190px;
  }
  .field.jours select { min-width: 90px; }
  .date-wrap[hidden] { display: none; }
  .field-checkbox { display: flex; flex-direction: column; }
  .field-checkbox label.checkbox {
    display: flex;
    align-items: center;
    gap: 6px;
    color: var(--text);
    font-size: 0.9rem;
    margin: 0;
    white-space: nowrap;
  }
  .field-checkbox input[type=checkbox] { width: 16px; height: 16px; }
  button {
    font: inherit;
    font-weight: 600;
    padding: 9px 18px;
    border-radius: 8px;
    border: 0;
    background: var(--accent);
    color: #fff;
    cursor: pointer;
  }
  button:disabled { opacity: 0.55; cursor: progress; }
  .status { margin: 12px 0 0; font-size: 0.9rem; min-height: 1.2em; }
  .status.ok { color: var(--ok); }
  .status.ko { color: var(--ko); }
  .status a { color: inherit; }
  footer { text-align: center; margin-top: 28px; font-size: 0.85rem; }
  footer a { color: var(--muted); }
  @media (max-width: 520px) {
    .fields { flex-direction: column; align-items: stretch; }
    select, input[type=text], button { width: 100%; }
  }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>Tableau de bord</h1>
  </header>

  <div class="cards">

    <!--carte:controle_stocks-->
    <section class="card">
      <h2>Contrôle Stocks</h2>
      <p class="hint">Télécharge les stocks et envoie le mail de contrôle.</p>
      <form data-workflow="controle_stocks">
        <div class="fields">
          <div class="field jours">
            <label for="cs-jours">Jours cumulés</label>
            <select id="cs-jours" name="jours">
              <option value="1" selected>1</option>
              <option value="2">2</option>
              <option value="3">3</option>
              <option value="4">4</option>
              <option value="5">5</option>
              <option value="6">6</option>
              <option value="7">7</option>
            </select>
          </div>
          <div class="field">
            <label for="cs-mode">Dernier jour de ventes</label>
            <select id="cs-mode" name="mode" data-date-toggle>
              <option value="auto" selected>Automatique (hier, samedi le lundi)</option>
              <option value="jour">Aujourd'hui</option>
              <option value="hier">Hier</option>
              <option value="avant_hier">Avant-hier</option>
              <option value="date">Saisir une date…</option>
            </select>
          </div>
          <div class="field date-wrap" hidden>
            <label for="cs-date">Date</label>
            <input type="text" id="cs-date" name="date" placeholder="JJ/MM/AAAA"
                   inputmode="numeric" autocomplete="off">
          </div>
          <button type="submit">Lancer le contrôle</button>
        </div>
        <p class="status" role="status"></p>
      </form>
    </section>

    <!--carte:anticipation-->
    <section class="card">
      <h2>Anticipation Commandes</h2>
      <p class="hint">Récupère, archive et envoie le PDF d'anticipation.</p>
      <form data-workflow="anticipation">
        <div class="fields">
          <div class="field">
            <label for="an-mode">Commandes</label>
            <select id="an-mode" name="mode" data-date-toggle>
              <option value="jour" selected>Du jour</option>
              <option value="demain">De demain</option>
              <option value="date">Saisir une date…</option>
            </select>
          </div>
          <div class="field date-wrap" hidden>
            <label for="an-date">Date</label>
            <input type="text" id="an-date" name="date" placeholder="JJ/MM/AAAA"
                   inputmode="numeric" autocomplete="off">
          </div>
          <button type="submit">Lancer l'anticipation</button>
        </div>
        <p class="status" role="status"></p>
      </form>
    </section>

    <!--carte:generer_ventes-->
    <section class="card">
      <h2>Générer Ventes</h2>
      <p class="hint">Génère le fichier des ventes de la journée choisie.</p>
      <form data-workflow="generer_ventes">
        <div class="fields">
          <div class="field">
            <label for="gv-mode">Jour</label>
            <select id="gv-mode" name="mode" data-date-toggle>
              <option value="jour" selected>Aujourd'hui</option>
              <option value="hier">Hier</option>
              <option value="avant_hier">Avant-hier</option>
              <option value="date">Saisir une date…</option>
            </select>
          </div>
          <div class="field date-wrap" hidden>
            <label for="gv-date">Date</label>
            <input type="text" id="gv-date" name="date" placeholder="JJ/MM/AAAA"
                   inputmode="numeric" autocomplete="off">
          </div>
          <button type="submit">Générer les ventes</button>
        </div>
        <p class="status" role="status"></p>
      </form>
    </section>

    <!--carte:cumul_controle_stocks-->
    <section class="card">
      <h2>Cumul Contrôle Stocks</h2>
      <p class="hint">Additionne, gencod par gencod, les écarts du contrôle de stocks
        sur la période choisie (hors stocks insuffisants et articles à déloter).</p>
      <form data-workflow="cumul_controle_stocks">
        <div class="fields">
          <div class="field">
            <label for="ccs-debut">Du</label>
            <input type="text" id="ccs-debut" name="date_debut" placeholder="JJ/MM/AAAA"
                   inputmode="numeric" autocomplete="off" required>
          </div>
          <div class="field">
            <label for="ccs-fin">Au</label>
            <input type="text" id="ccs-fin" name="date_fin" placeholder="JJ/MM/AAAA"
                   inputmode="numeric" autocomplete="off" required>
          </div>
          <button type="submit">Lancer le cumul</button>
        </div>
        <p class="status" role="status"></p>
      </form>
    </section>

    <!--carte:calculer_stocks_insuffisants-->
    <section class="card">
      <h2>Calculer Stocks Insuffisants</h2>
      <p class="hint">Stock du jour moins les commandes d'aujourd'hui et toutes les commandes futures
        (jusqu'à J+7), ou des jours choisis : envoie le PDF des stocks insuffisants par mail aux deux adresses du
        contrôle de stocks, puis dépose le fichier J1 dans MobUDrive (stock.xlsx).</p>
      <form data-workflow="calculer_stocks_insuffisants">
        <div class="fields">
          <div class="field">
            <label for="csi-mode">Jours de ventes</label>
            <select id="csi-mode" name="mode" data-date-toggle>
              <option value="auto" selected>Aujourd'hui + commandes futures (J+7)</option>
              <option value="dates">Saisir des dates…</option>
            </select>
          </div>
          <div class="field date-wrap" hidden>
            <label for="csi-dates">Date(s)</label>
            <input type="text" id="csi-dates" name="dates" placeholder="16/11/2026 17/11/2026"
                   autocomplete="off">
          </div>
          <div class="field">
            <label for="csi-j1">Fichier J1</label>
            <input type="text" id="csi-j1" name="j1" value="j1.xlsx" autocomplete="off">
          </div>
          <div class="field">
            <label for="csi-seuil">Seuil (stock restant ≤)</label>
            <select id="csi-seuil" name="seuil">
              <option value="2" selected>2</option>
              <option value="3">3</option>
              <option value="4">4</option>
              <option value="5">5</option>
            </select>
          </div>
          <button type="submit">Calculer</button>
        </div>
        <p class="status" role="status"></p>
      </form>
    </section>

    <!--carte:deplacer_commandes-->
    <section class="card">
      <h2>Déplacer commandes</h2>
      <p class="hint">Client pas venu ou commande décalée : déplace le bon de commande
        vers un autre jour pour garder les ventes et le contrôle de stock justes.</p>
      <form data-workflow="deplacer_commandes">
        <div class="fields">
          <div class="field">
            <label for="dc-numeros">N° de commande(s)</label>
            <input type="text" id="dc-numeros" name="numeros" placeholder="54868421 54868422"
                   inputmode="numeric" autocomplete="off" required>
          </div>
          <div class="field">
            <label for="dc-mode">Vers</label>
            <select id="dc-mode" name="mode" data-date-toggle>
              <option value="lendemain" selected>Lendemain de la commande</option>
              <option value="jour">Aujourd'hui</option>
              <option value="demain">Demain</option>
              <option value="apres_demain">Après-demain</option>
              <option value="date">Saisir une date…</option>
            </select>
          </div>
          <div class="field date-wrap" hidden>
            <label for="dc-date">Date</label>
            <input type="text" id="dc-date" name="date" placeholder="JJ/MM/AAAA ou JJ/MM"
                   inputmode="numeric" autocomplete="off">
          </div>
          <div class="field field-checkbox">
            <label for="dc-forcer">&nbsp;</label>
            <label class="checkbox">
              <input type="checkbox" id="dc-forcer" name="forcer">
              Forcer (tout de suite, commande pas préparée)
            </label>
            <label class="checkbox">
              <input type="checkbox" id="dc-supprimer" name="supprimer">
              Supprimer (au lieu de déplacer)
            </label>
          </div>
          <button type="submit">Déplacer</button>
        </div>
        <p class="status" role="status"></p>
      </form>
    </section>
    <!--carte:manquants-->
    <section class="card">
      <h2>Manquants</h2>
      <p class="hint">PDF par rayon (ELDPH) des ruptures et substitutions du fichier déposé
        dans GITHUB &gt; Manquants, et détail par préparateur.</p>
      <form data-workflow="manquants">
        <div class="fields">
          <div class="field">
            <label for="mq-mode">Jour</label>
            <select id="mq-mode" name="mode" data-date-toggle>
              <option value="jour" selected>Aujourd'hui</option>
              <option value="hier">Hier</option>
              <option value="date">Saisir une date…</option>
            </select>
          </div>
          <div class="field date-wrap" hidden>
            <label for="mq-date">Date</label>
            <input type="text" id="mq-date" name="date" placeholder="JJ/MM/AAAA"
                   inputmode="numeric" autocomplete="off">
          </div>
          <button type="submit">Générer les manquants</button>
        </div>
        <p class="status" role="status"></p>
      </form>
    </section>
<!--fin-cartes-->
  </div>

  <!--pied-->
  <footer>
    <a href="https://github.com/${REPO_OWNER}/${REPO_NAME}/actions" target="_blank" rel="noopener">
      Voir tous les runs sur GitHub Actions
    </a>
  </footer>
  <!--fin-pied-->
</div>

<script>
document.querySelectorAll('select[data-date-toggle]').forEach((select) => {
  const wrap = select.closest('form').querySelector('.date-wrap');
  const sync = () => { wrap.hidden = !['date', 'dates'].includes(select.value); };
  select.addEventListener('change', sync);
  sync();
});

document.querySelectorAll('form[data-workflow]').forEach((form) => {
  const button = form.querySelector('button');
  const status = form.querySelector('.status');

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const params = Object.fromEntries(new FormData(form).entries());
    button.disabled = true;
    status.className = 'status';
    status.textContent = 'Lancement en cours…';

    try {
      const response = await fetch('/dispatch', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ workflow: form.dataset.workflow, params }),
      });
      const data = await response.json();
      status.className = 'status ' + (data.ok ? 'ok' : 'ko');
      status.textContent = data.message;
      if (data.ok && data.runsUrl) {
        status.insertAdjacentHTML(
          'beforeend',
          ' <a href="' + data.runsUrl + '" target="_blank" rel="noopener">Voir le run</a>'
        );
      }
    } catch (err) {
      status.className = 'status ko';
      status.textContent = 'Impossible de contacter le serveur. Réessaie.';
    } finally {
      button.disabled = false;
    }
  });
});
</script>
</body>
</html>`;

/**
 * Page sans les cartes des workflows masqués, et sans le lien "Voir tous les
 * runs" si la variable SANS_LIEN_RUNS est définie (worker "wf2").
 */
function renderPage(hidden, env) {
  let page = PAGE.replace(
    /[ ]*<!--carte:(\w+)-->([\s\S]*?)(?=[ ]*<!--carte:|<!--fin-cartes-->)/g,
    (bloc, cle) => (hidden.has(cle) ? '' : bloc)
  );
  if (env && env.SANS_LIEN_RUNS) {
    page = page.replace(/[ ]*<!--pied-->[\s\S]*?<!--fin-pied-->\n?/, '');
  }
  return page;
}

/* ------------------------------------------------------------------ fetch */

/**
 * Trace de chaque clic sur un bouton « Lancer » : qui (adresse IP, appareil,
 * localisation approximative fournie par Cloudflare), quoi et le résultat.
 * Visible dans Cloudflare → Workers & Pages → wf / wf2 → Observability
 * (activé par [observability] dans wrangler.toml). Rien n'est écrit dans le
 * dépôt ni dans GitHub Actions.
 */
function journaliserClic(request, workflow, inputs, failureStatus) {
  const cf = request.cf || {};
  console.log(
    JSON.stringify({
      evenement: 'lancement',
      workflow: workflow.file,
      parametres: inputs,
      resultat: failureStatus ? `echec HTTP ${failureStatus}` : 'ok',
      ip: request.headers.get('cf-connecting-ip') || '',
      appareil: request.headers.get('user-agent') || '',
      langue: request.headers.get('accept-language') || '',
      pays: cf.country || '',
      region: cf.region || '',
      ville: cf.city || '',
      operateur: cf.asOrganization || '',
    })
  );
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (request.method === 'POST' && url.pathname === '/dispatch') {
      let body;
      try {
        body = await request.json();
      } catch (err) {
        return json({ ok: false, message: 'Requête invalide.' }, 400);
      }

      const key = body && body.workflow;
      const workflow = Object.hasOwn(WORKFLOWS, key) && !hiddenWorkflows(env).has(key)
        ? WORKFLOWS[key]
        : null;
      if (!workflow) {
        return json({ ok: false, message: 'Workflow inconnu.' }, 400);
      }

      let built;
      try {
        built = workflow.buildInputs((body && body.params) || {});
      } catch (err) {
        return json({ ok: false, message: err.message }, 400);
      }

      const failureStatus = await dispatchWorkflow(workflow, built.inputs, env.GH_TOKEN);
      journaliserClic(request, workflow, built.inputs, failureStatus);
      if (failureStatus) {
        return json(
          {
            ok: false,
            message: `Le déclenchement a échoué (code ${failureStatus}). Contacte l'administrateur.`,
          },
          502
        );
      }

      return json({
        ok: true,
        message: `${workflow.label} lancé ✅ — ${built.detail}.`,
        runsUrl: `${ACTIONS_URL}/${workflow.file}`,
      });
    }

    if (url.pathname !== '/') {
      return new Response('Not found', { status: 404 });
    }

    return new Response(renderPage(hiddenWorkflows(env), env), {
      headers: {
        'content-type': 'text/html; charset=utf-8',
        'cache-control': 'no-store',
      },
    });
  },
};
