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
    // Exécuté par le téléphone (relais_telephone.py), GitHub en secours.
    cheminTelephone: '/controle',
    aVerifier: 'tes mails',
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
    // Exécuté par le téléphone (relais_telephone.py), GitHub en secours.
    cheminTelephone: '/tache/anticipation_commandes',
    aVerifier: 'tes mails',
    inputsGithub: { secours: 'true' },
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

  calculer_stocks_insuffisants: {
    file: 'calculer_stocks_insuffisants.yml',
    // Exécuté par le téléphone (relais_telephone.py), GitHub en secours.
    cheminTelephone: '/tache/calculer_stocks_insuffisants',
    aVerifier: 'tes mails',
    // Téléphone déjà essayé d'ici : le workflow ne le lui propose pas à nouveau.
    inputsGithub: { secours: 'true' },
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
    cheminTelephone: '/tache/manquants',
    aVerifier: 'le dossier GITHUB > Manquants',
    inputsGithub: { secours: 'true' },
    label: 'Manquants',
    buildInputs() {
      return { inputs: {}, detail: 'fichier du dossier GITHUB > Manquants' };
    },
  },

  deplacer_commandes: {
    file: 'deplacer_commandes.yml',
    // Exécuté par le téléphone (relais_telephone.py), GitHub en secours.
    cheminTelephone: '/deplacer',
    aVerifier: 'sur Drive',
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

// Relais du téléphone vu depuis le tunnel Workers VPC (telephone/README.md).
const URL_TELEPHONE = 'http://127.0.0.1:8787';
const DELAI_TELEPHONE_MS = 5000;

function appelTelephone(env, chemin, options) {
  const delai = new Promise((_, refus) => {
    setTimeout(() => refus(new Error('délai dépassé')), DELAI_TELEPHONE_MS);
  });
  return Promise.race([delai, env.TELEPHONE.fetch(URL_TELEPHONE + chemin, options)]);
}

/**
 * Confie la demande au téléphone. Renvoie :
 *  - 'accepte'   : il s'en charge (et repasse lui-même à GitHub en cas d'échec) ;
 *  - 'absent'    : il ne répond pas → GitHub, tout de suite ou plus tard (signalerMuet) ;
 *  - 'refuse'    : il n'a rien pris (non configuré, refus 4xx) → GitHub ;
 *  - 'incertain' : demande envoyée sans confirmation. Ne pas la rejouer sur
 *    GitHub : un « lendemain » forcé serait appliqué deux fois, un contrôle
 *    de stock enverrait deux mails.
 * D'où le test préalable par /sante, qui ne lance rien.
 */
async function confierAuTelephone(env, chemin, inputs) {
  if (!env.TELEPHONE || !env.RELAIS_TOKEN) return 'refuse';
  try {
    const sante = await appelTelephone(env, '/sante');
    if (!sante.ok) return 'absent';
  } catch (err) {
    console.log(`téléphone injoignable (${err && err.message})`);
    return 'absent';
  }
  try {
    const reponse = await appelTelephone(env, chemin, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${env.RELAIS_TOKEN}`,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(inputs),
    });
    if (reponse.ok) return 'accepte';
    console.log(`téléphone : HTTP ${reponse.status}`);
    return reponse.status < 500 ? 'refuse' : 'incertain';
  } catch (err) {
    console.log(`téléphone sans confirmation (${err && err.message})`);
    return 'incertain';
  }
}

/**
 * Téléphone muet : le worker gmailpush décide (DELAIS) et garde la demande si
 * GitHub doit attendre. { action: 'github' | 'reporte', heure, suspendu, fin }.
 */
async function signalerMuet(env, workflow, inputs) {
  try {
    const objet = env.DEBOUNCE.get(env.DEBOUNCE.idFromName('unique'));
    const reponse = await objet.fetch('https://debounce/muet', {
      method: 'POST',
      body: JSON.stringify({
        nom: workflow.file.replace('.yml', ''), chemin: workflow.cheminTelephone, inputs,
      }),
    });
    if (reponse.ok) return await reponse.json();
  } catch (err) {
    console.log(`report impossible (${err && err.message})`);
  }
  return { action: 'github' };
}

/**
 * Relais GitHub quand le téléphone ne répond pas : l'état est gardé par le
 * Durable Object du worker gmailpush, qui l'applique aussi à ses lancements.
 * Sans `reglage` ({ suspendu, fin }) : lecture. Lève une erreur si l'état est
 * inaccessible.
 */
async function relaisGithub(env, reglage) {
  const objet = env.DEBOUNCE.get(env.DEBOUNCE.idFromName('unique'));
  const reponse = await objet.fetch('https://debounce/relais', reglage
    ? { method: 'POST', body: JSON.stringify(reglage) } : {});
  if (!reponse.ok) throw new Error(`HTTP ${reponse.status}`);
  const { suspendu, fin } = await reponse.json();
  return { suspendu: suspendu === true, fin: fin ? texteHeure(fin) : null };
}

/** « à 20:30 », ou « au lundi 28/12 à 06:00 » si ce n'est pas aujourd'hui (Paris). */
function texteHeure(instant) {
  const format = (options) => new Intl.DateTimeFormat('fr-FR', { timeZone: 'Europe/Paris', ...options })
    .format(new Date(instant));
  const heure = format({ hour: '2-digit', minute: '2-digit' });
  const { y, m, d } = parisYMD(new Date(instant));
  if (formatDDMMYYYY(y, m, d) === parisDateShifted(0)) return `à ${heure}`;
  return `au ${format({ weekday: 'long' })} ${format({ day: '2-digit', month: '2-digit' })} à ${heure}`;
}

/** Fin de suspension choisie sur la carte (ms), null = sans limite. */
function finSuspension({ mode, heure }) {
  if (mode === 'sans') return null;
  if (/^(30|60|120|180|240|360|480|720)$/.test(mode)) return Date.now() + Number(mode) * 60000;
  if (mode !== 'heure' || !/^([01]\d|2[0-3]):[0-5]\d$/.test(heure)) throw new Error('Heure invalide (HH:MM).');
  // Prochaine fois qu'il sera cette heure à Paris, changements d'heure compris.
  const horloge = new Intl.DateTimeFormat('fr-FR', {
    timeZone: 'Europe/Paris', hour: '2-digit', minute: '2-digit',
  });
  const minute = Math.floor(Date.now() / 60000);
  for (let i = 1; i <= 26 * 60; i++) {
    const instant = (minute + i) * 60000;
    if (horloge.format(new Date(instant)) === heure) return instant;
  }
  throw new Error('Heure invalide.');
}

/** Carte « Relais GitHub » : GET = état, POST { suspendu, mode, heure } = suspendre ou réactiver. */
async function routeRelais(request, env) {
  if (!['GET', 'POST'].includes(request.method)) {
    return json({ ok: false, message: 'Méthode non autorisée.' }, 405);
  }
  let demande;
  if (request.method === 'POST') {
    const corps = await request.json().catch(() => null);
    if (!corps || typeof corps.suspendu !== 'boolean') {
      return json({ ok: false, message: 'Requête invalide.' }, 400);
    }
    try {
      demande = corps.suspendu
        ? { suspendu: true, fin: finSuspension({ mode: String(corps.mode ?? 'sans'), heure: String(corps.heure ?? '') }) }
        : { suspendu: false };
    } catch (err) {
      return json({ ok: false, message: err.message }, 400);
    }
  }
  try {
    const etat = await relaisGithub(env, demande);
    if (demande) journaliserClic(request, { file: 'relais_github' }, etat, null, 'wf');
    return json({ ok: true, ...etat });
  } catch (err) {
    console.log(`relais GitHub : ${err && err.message}`);
    return json({ ok: false, message: 'État du relais inaccessible. Réessaie.' }, 502);
  }
}

/** Carte « Batterie du téléphone » : relevés gardés 7 jours par le worker gmailpush. */
async function routeBatterie(request, env) {
  if (request.method !== 'GET') return json({ ok: false, message: 'Méthode non autorisée.' }, 405);
  try {
    const objet = env.DEBOUNCE.get(env.DEBOUNCE.idFromName('unique'));
    const reponse = await objet.fetch('https://debounce/batterie');
    if (!reponse.ok) throw new Error(`HTTP ${reponse.status}`);
    return json({ ok: true, releves: await reponse.json() });
  } catch (err) {
    console.log(`batterie : ${err && err.message}`);
    return json({ ok: false, message: 'Historique inaccessible. Réessaie.' }, 502);
  }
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
  select, input[type=text], input[type=time] {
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
  .produit { border-top: 1px solid var(--border); padding: 12px 0; }
  .produit p { margin: 0 0 8px; overflow-wrap: anywhere; }
  .produit small { color: var(--muted); }
  .produit .actions { display: flex; flex-wrap: wrap; gap: 8px; }
  .produit .actions > * {
    width: auto; margin: 0; padding: 7px 12px; border-radius: 8px;
    border: 1px solid var(--border); background: var(--bg); color: var(--text);
    font: inherit; font-size: 0.88rem; font-weight: 600; text-decoration: none; cursor: pointer;
  }
  .produit .actions > .principal { background: var(--accent); border-color: var(--accent); color: #fff; }
  .produit img { display: block; max-width: 200px; max-height: 200px; margin: 0 0 8px; background: #fff; }
  .produit.fait { opacity: 0.6; }
  .bat-tete { display: flex; flex-wrap: wrap; gap: 8px 16px; align-items: center; justify-content: space-between; }
  .bat-tete strong { font-size: 1.7rem; margin-right: 8px; }
  .bat-tete small { color: var(--muted); }
  .bat-tete select { min-width: 0; width: auto; }
  .bat-graphe { position: relative; margin-top: 10px; }
  .bat-graphe svg { display: block; width: 100%; height: 190px; touch-action: pan-y; }
  .bat-graphe text { fill: var(--muted); font-size: 11px; }
  .bat-grille { stroke: var(--border); stroke-width: 1; }
  .bat-seuil { stroke: var(--muted); stroke-width: 1; stroke-dasharray: 4 4; }
  .bat-charge { fill: var(--accent); opacity: 0.16; }
  .bat-ligne { fill: none; stroke: var(--accent); stroke-width: 2; stroke-linejoin: round; stroke-linecap: round; }
  .bat-point { fill: var(--accent); stroke: var(--card); stroke-width: 2; }
  .bat-bulle {
    position: absolute; top: 0; padding: 5px 9px; border-radius: 8px; pointer-events: none;
    background: var(--card); border: 1px solid var(--border); font-size: 0.82rem; white-space: nowrap;
  }
  .bat-bulle[hidden] { display: none; }
  .bat-legende { margin: 6px 0 0; color: var(--muted); font-size: 0.82rem; }
  .bat-legende i {
    display: inline-block; width: 14px; height: 10px; margin-right: 6px; border-radius: 2px;
    background: var(--accent); opacity: 0.3;
  }
  footer { text-align: center; margin-top: 28px; font-size: 0.85rem; }
  footer a { color: var(--muted); }
  /* Grand écran : cartes côte à côte (2 ou 3 colonnes selon la largeur). */
  @media (min-width: 1100px) {
    .wrap { max-width: 1500px; }
    /* 3 colonnes fixes (remplies par le script, voir COLONNES) : chaque carte
       se place juste sous la précédente, sans trou. */
    .cards.colonnes { display: grid; grid-template-columns: repeat(3, 1fr); gap: 18px; align-items: start; }
    .colonne { display: grid; gap: 18px; }
  }
  @media (max-width: 520px) {
    .fields { flex-direction: column; align-items: stretch; }
    select, input[type=text], input[type=time], button { width: 100%; }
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
      <p class="hint">PDF par personne des ruptures et substitutions du fichier déposé
        dans GITHUB &gt; Manquants.</p>
      <form data-workflow="manquants">
        <div class="fields">
          <button type="submit">Générer les manquants</button>
        </div>
        <p class="status" role="status"></p>
      </form>
    </section>

    <!--carte:visuels_manquants-->
    <section class="card" data-carte="visuels_manquants">
      <h2>Visuels manquants</h2>
      <p class="hint">10 produits à la fois, les plus commandés d'abord. Sur Courses U, appui long
        sur la photo &gt; Ouvrir l'image dans un nouvel onglet, copie son adresse, puis Coller ici :
        la photo est reprise en 400 px.</p>
      <div id="vm-liste"></div>
      <button type="button" id="vm-suivants">Voir 10 produits</button>
      <p class="status" id="vm-status" role="status"></p>
    </section>

    <!--carte:relais_github-->
    <section class="card" data-carte="relais_github">
      <h2>Relais GitHub</h2>
      <p class="hint">Quand le téléphone ne répond pas, GitHub prend le relais : tout de suite pour
        l'anticipation et les stocks, après 15 min pour les commandes, 1 h pour le reste. Suspendu, il
        ne lance plus rien : tout attend le retour du téléphone.</p>
      <form id="rg-form">
        <div class="fields">
          <div class="field">
            <label for="rg-mode">Suspendre</label>
            <select id="rg-mode" name="mode">
              <option value="sans" selected>Sans limite</option>
              <option value="heure">Jusqu'à une heure…</option>
              <option value="30">Pendant 30 min</option>
              <option value="60">Pendant 1 h</option>
              <option value="120">Pendant 2 h</option>
              <option value="180">Pendant 3 h</option>
              <option value="240">Pendant 4 h</option>
              <option value="360">Pendant 6 h</option>
              <option value="480">Pendant 8 h</option>
              <option value="720">Pendant 12 h</option>
            </select>
          </div>
          <div class="field date-wrap" id="rg-heure-bloc" hidden>
            <label for="rg-heure">Heure de fin</label>
            <input type="time" id="rg-heure" name="heure">
          </div>
          <button type="submit" id="rg-bouton" disabled>Suspendre le relais</button>
          <button type="button" id="rg-reactiver" hidden>Réactiver le relais</button>
        </div>
        <p class="status" id="rg-status" role="status">Lecture de l'état…</p>
      </form>
    </section>

    <!--carte:batterie-->
    <section class="card" data-carte="batterie">
      <h2>Batterie du téléphone</h2>
      <div class="bat-tete">
        <div><strong id="bat-niveau"></strong><small id="bat-detail"></small></div>
        <select id="bat-periode" aria-label="Période">
          <option value="24">24 h</option>
          <option value="48" selected>48 h</option>
          <option value="168">7 jours</option>
        </select>
      </div>
      <div class="bat-graphe" id="bat-graphe"></div>
      <p class="bat-legende" id="bat-legende" hidden><i></i>En charge</p>
      <p class="status" id="bat-status" role="status">Lecture de l'historique…</p>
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
// Grand écran : répartition des cartes en 3 colonnes (Manquants en bas à gauche).
// Petit écran : ordre d'origine, une carte sous l'autre.
(() => {
  const COLONNES = [
    ['controle_stocks', 'anticipation', 'manquants'],
    ['generer_ventes', 'calculer_stocks_insuffisants', 'relais_github'],
    ['deplacer_commandes', 'visuels_manquants', 'batterie'],
  ];
  const conteneur = document.querySelector('.cards');
  const cartes = [...conteneur.querySelectorAll('.card')];
  const cle = (carte) => carte.dataset.carte || carte.querySelector('form[data-workflow]')?.dataset.workflow;
  const grand = matchMedia('(min-width: 1100px)');
  const disposer = () => {
    conteneur.replaceChildren();
    conteneur.classList.toggle('colonnes', grand.matches);
    if (!grand.matches) { conteneur.append(...cartes); return; }
    const cols = COLONNES.map(() => document.createElement('div'));
    cols.forEach((c) => { c.className = 'colonne'; conteneur.append(c); });
    for (const carte of cartes) {
      const i = COLONNES.findIndex((liste) => liste.includes(cle(carte)));
      cols[i === -1 ? 2 : i].append(carte);
    }
  };
  grand.addEventListener('change', disposer);
  disposer();
})();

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

// Relais GitHub : état, puis bouton suspendre / réactiver.
(() => {
  const bouton = document.getElementById('rg-bouton');
  if (!bouton) return;
  const reactiver = document.getElementById('rg-reactiver');
  const mode = document.getElementById('rg-mode');
  const heure = document.getElementById('rg-heure');
  const statut = document.getElementById('rg-status');
  let suspendu = null;

  mode.addEventListener('change', () => {
    const choisie = mode.value === 'heure';
    document.getElementById('rg-heure-bloc').hidden = !choisie;
    heure.required = choisie;
  });

  async function appeler(demande) {
    bouton.disabled = reactiver.disabled = true;
    try {
      const reponse = await fetch('/relais-github', demande && {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify(demande),
      });
      const data = await reponse.json();
      if (!data.ok) throw new Error(data.message);
      suspendu = data.suspendu;
      bouton.textContent = suspendu ? 'Modifier la durée' : 'Suspendre le relais';
      reactiver.hidden = !suspendu;
      statut.className = 'status ' + (suspendu ? 'ko' : 'ok');
      statut.textContent = !suspendu ? 'Relais actif ✅'
        : data.fin ? "Relais suspendu jusqu'" + data.fin + ' ⏸️'
          : "Relais suspendu jusqu'à ce que tu le réactives ⏸️";
    } catch (err) {
      if (suspendu === null) bouton.textContent = 'Réessayer';
      statut.className = 'status ko';
      statut.textContent = err.message || 'Impossible de contacter le serveur. Réessaie.';
    } finally {
      bouton.disabled = reactiver.disabled = false;
    }
  }

  document.getElementById('rg-form').addEventListener('submit', (event) => {
    event.preventDefault();
    appeler(suspendu === null ? undefined : { suspendu: true, mode: mode.value, heure: heure.value });
  });
  reactiver.addEventListener('click', () => appeler({ suspendu: false }));
  appeler();
})();

// Visuels manquants : 10 produits, une image collée ou choisie pour chacun.
(() => {
  const liste = document.getElementById('vm-liste');
  if (!liste) return;
  const bouton = document.getElementById('vm-suivants');
  const statut = document.getElementById('vm-status');
  const TAILLE = 400;
  let depuis = 0;

  const element = (balise, texte, classe) => {
    const e = document.createElement(balise);
    if (texte) e.textContent = texte;
    if (classe) e.className = classe;
    return e;
  };
  const dire = (cible, texte, ok) => {
    cible.className = 'status ' + (ok ? 'ok' : 'ko');
    cible.textContent = texte;
  };

  async function enPng(fichier) {
    const image = await createImageBitmap(fichier);
    const echelle = Math.min(1, TAILLE / Math.max(image.width, image.height));
    const toile = document.createElement('canvas');
    toile.width = Math.max(1, Math.round(image.width * echelle));
    toile.height = Math.max(1, Math.round(image.height * echelle));
    toile.getContext('2d').drawImage(image, 0, 0, toile.width, toile.height);
    const png = await new Promise((suite) => toile.toBlob(suite, 'image/png'));
    return {
      png,
      taille: image.width + ' × ' + image.height,
      petite: Math.max(image.width, image.height) < TAILLE,
    };
  }

  // Adresse de la photo (copiée, ou jointe à « Copier l'image » sur PC), demandée en 400 px.
  function adressePhoto(texte) {
    const trouve = texte.replaceAll('&amp;', '&').match(/https:[/][/]static[.]coursesu[.]com[/][^ "'<>]+/);
    if (!trouve) return null;
    const url = new URL(trouve[0]);
    url.searchParams.set('sw', TAILLE);
    url.searchParams.set('sh', TAILLE);
    if (!url.searchParams.has('sm')) url.searchParams.set('sm', 'fit');
    return url.href;
  }

  async function contenuColle() {
    let image = null;
    let adresse = null;
    for (const item of await navigator.clipboard.read()) {
      for (const type of item.types) {
        if (type.startsWith('image/')) image = image || await item.getType(type);
        else if (type.startsWith('text/')) {
          adresse = adresse || adressePhoto(await (await item.getType(type)).text());
        }
      }
    }
    return { adresse, image };
  }

  function ajouter(produit) {
    const ligne = element('div', '', 'produit');
    const titre = element('p', produit.libelle || 'Produit sans libellé');
    titre.append(document.createElement('br'), element('small', produit.ean));
    const apercu = element('div');
    const actions = element('div', '', 'actions');
    const etat = element('p', '', 'status');
    ligne.append(titre, apercu, actions, etat);
    liste.append(ligne);

    async function envoyer(chemin, corps, message) {
      for (const b of actions.children) b.disabled = true;
      try {
        const reponse = await fetch(chemin, { method: 'PUT', body: corps });
        const data = await reponse.json();
        if (!data.ok) throw new Error(data.message);
        apercu.replaceChildren();
        actions.replaceChildren();
        ligne.classList.add('fait');
        dire(etat, message, true);
      } catch (err) {
        for (const b of actions.children) b.disabled = false;
        dire(etat, err.message || 'Envoi impossible.', false);
      }
    }

    async function montrer(fichier, garderEtat) {
      let resultat;
      try {
        resultat = await enPng(fichier);
      } catch (err) {
        dire(etat, 'Image illisible.', false);
        return;
      }
      const image = element('img');
      image.alt = 'Aperçu';
      image.src = URL.createObjectURL(resultat.png);
      apercu.replaceChildren(image, element('small', resultat.taille + ' px'
        + (resultat.petite ? ' ⚠️ petite image, moins de ' + TAILLE + ' px' : '')));
      const valider = element('button', 'Valider', 'principal');
      valider.addEventListener('click', () => envoyer('/visuels/' + produit.ean + '.png', resultat.png, 'Visuel ajouté ✅'));
      const annuler = element('button', 'Annuler');
      annuler.addEventListener('click', () => { apercu.replaceChildren(); choisir(); });
      actions.replaceChildren(valider, annuler);
      if (!garderEtat) etat.textContent = '';
    }

    function choisir() {
      const lien = element('a', 'Ouvrir Courses U');
      lien.href = 'https://www.coursesu.com/recherche?q=' + (produit.ean.replace(/^0+/, '') || produit.ean);
      lien.target = '_blank';
      lien.rel = 'noopener';
      const coller = element('button', 'Coller', 'principal');
      coller.addEventListener('click', async () => {
        let colle;
        try {
          colle = await contenuColle();
        } catch (err) {
          dire(etat, "Le navigateur refuse l'accès au presse-papiers : autorise-le, ou utilise Fichier.", false);
          return;
        }
        if (colle.adresse) {
          etat.className = 'status';
          etat.textContent = 'Récupération de la photo…';
          const reponse = await fetch('/visuels/photo?url=' + encodeURIComponent(colle.adresse)).catch(() => null);
          if (reponse && reponse.ok) {
            await montrer(await reponse.blob());
            return;
          }
          // Refus de Courses U : la même photo en 400 px s'ouvre dans le navigateur.
          dire(etat, 'Courses U refuse la récupération. ', false);
          const grande = element('a', 'Ouvre la photo en 400 px');
          grande.href = colle.adresse;
          grande.target = '_blank';
          grande.rel = 'noopener noreferrer';
          etat.append(grande, ", appui long > Copier l'image, puis Coller.");
          if (!colle.image) return;
          etat.append(' En attendant, voici la petite image copiée.');
        }
        if (colle.image) await montrer(colle.image, Boolean(colle.adresse));
        else dire(etat, "Ni adresse de photo Courses U, ni image copiée.", false);
      });
      const fichier = element('label', 'Fichier');
      const champ = element('input');
      champ.type = 'file';
      champ.accept = 'image/*';
      champ.hidden = true;
      champ.addEventListener('change', () => { if (champ.files[0]) montrer(champ.files[0]); });
      fichier.append(champ);
      const introuvable = element('button', 'Introuvable');
      introuvable.addEventListener('click', () => envoyer('/visuels/' + produit.ean + '/introuvable', null, 'Ne sera plus proposé.'));
      actions.replaceChildren(lien, coller, fichier, introuvable);
    }
    choisir();
  }

  bouton.addEventListener('click', async () => {
    bouton.disabled = true;
    statut.className = 'status';
    statut.textContent = 'Recherche…';
    try {
      const produits = [];
      let fin = false;
      while (produits.length < 10 && !fin) {
        const reponse = await fetch('/visuels/manquants?depuis=' + depuis + '&nombre=' + (10 - produits.length));
        const data = await reponse.json();
        if (!data.ok) throw new Error(data.message);
        produits.push(...data.produits);
        fin = data.suite === null;
        if (!fin) depuis = data.suite;
      }
      liste.replaceChildren();
      produits.forEach(ajouter);
      depuis = fin ? 0 : depuis;
      bouton.textContent = fin ? 'Revenir au début' : '10 suivants';
      dire(statut, produits.length ? '' : 'Aucun visuel manquant ✅', true);
      if (produits.length) liste.scrollIntoView({ block: 'nearest' });
    } catch (err) {
      dire(statut, err.message || 'Impossible de contacter le serveur. Réessaie.', false);
    } finally {
      bouton.disabled = false;
    }
  });
})();

// Carte « Batterie du téléphone » : courbe du niveau, périodes de charge en fond.
(() => {
  const zone = document.getElementById('bat-graphe');
  if (!zone) return;
  const periode = document.getElementById('bat-periode');
  const statut = document.getElementById('bat-status');
  const HEURE = 3600000;
  const TROU = 40 * 60000; // relevés toutes les 15 min : au-delà, la courbe s'interrompt
  const SEUIL = 40;        // NIVEAU_FAIBLE de alerte_batterie.py
  let releves = [];

  const format = (options) => {
    const f = new Intl.DateTimeFormat('fr-FR', { timeZone: 'Europe/Paris', ...options });
    return (t) => f.format(new Date(t));
  };
  const heure = format({ hour: '2-digit', minute: '2-digit' });
  const jour = format({ weekday: 'short', day: 'numeric' });
  const heureSeule = format({ hour: 'numeric', hourCycle: 'h23' });
  const decrire = (r) => r[1] + ' %, ' + (r[2] ? 'en charge' : 'débranché') + ', '
    + r[3].toFixed(1).replace('.', ',') + ' °C';

  function svg(nom, attributs, parent, texte) {
    const e = document.createElementNS('http://www.w3.org/2000/svg', nom);
    for (const [cle, v] of Object.entries(attributs)) e.setAttribute(cle, v);
    if (texte !== undefined) e.textContent = texte;
    parent.append(e);
    return e;
  }

  function dessiner() {
    zone.replaceChildren();
    const heures = Number(periode.value);
    const fin = Date.now();
    const debut = fin - heures * HEURE;
    const vus = releves.filter((r) => r[0] >= debut);
    document.getElementById('bat-legende').hidden = !vus.length;
    statut.textContent = vus.length ? '' : 'Aucun relevé sur cette période.';
    if (!vus.length) return;

    const L = zone.clientWidth, H = 190, G = 38, D = 10, T = 8, B = 24;
    const x = (t) => G + (t - debut) / (fin - debut) * (L - G - D);
    const y = (n) => T + (100 - n) / 100 * (H - T - B);
    const s = svg('svg', { viewBox: '0 0 ' + L + ' ' + H, role: 'img',
      'aria-label': 'Niveau de batterie sur ' + periode.selectedOptions[0].text + ' : de '
        + Math.min(...vus.map((r) => r[1])) + ' à ' + Math.max(...vus.map((r) => r[1])) + ' %' }, zone);

    vus.forEach((r, i) => {
      const suivant = vus[i + 1];
      if (!r[2] || !suivant || suivant[0] - r[0] > TROU) return;
      svg('rect', { class: 'bat-charge', x: x(r[0]), y: T, width: x(suivant[0]) - x(r[0]), height: H - T - B }, s);
    });
    for (const n of [0, 50, 100]) {
      svg('line', { class: 'bat-grille', x1: G, x2: L - D, y1: y(n), y2: y(n) }, s);
      svg('text', { x: G - 6, y: y(n) + 4, 'text-anchor': 'end' }, s, n + ' %');
    }
    svg('line', { class: 'bat-seuil', x1: G, x2: L - D, y1: y(SEUIL), y2: y(SEUIL) }, s);
    svg('text', { x: G + 4, y: y(SEUIL) + 13 }, s, 'Alerte ' + SEUIL + ' %');

    const pas = heures === 24 ? 6 : heures === 48 ? 12 : 24;
    for (let t = Math.ceil(debut / HEURE) * HEURE; t <= fin; t += HEURE) {
      const h = parseInt(heureSeule(t), 10);
      if (h % pas || x(t) < G + 16 || x(t) > L - D - 16) continue;
      svg('line', { class: 'bat-grille', x1: x(t), x2: x(t), y1: H - B, y2: H - B + 4 }, s);
      svg('text', { x: x(t), y: H - 6, 'text-anchor': 'middle' }, s, h ? h + ' h' : jour(t));
    }

    let trace = '';
    vus.forEach((r, i) => {
      const suite = i && r[0] - vus[i - 1][0] <= TROU;
      trace += (suite ? 'L' : 'M') + x(r[0]).toFixed(1) + ' ' + y(r[1]).toFixed(1);
      if (!suite) trace += 'h0';
    });
    svg('path', { class: 'bat-ligne', d: trace }, s);

    const repere = svg('line', { class: 'bat-grille', y1: T, y2: H - B, visibility: 'hidden' }, s);
    const point = svg('circle', { class: 'bat-point', r: 5, visibility: 'hidden' }, s);
    const bulle = document.createElement('div');
    bulle.className = 'bat-bulle';
    bulle.hidden = true;
    zone.append(bulle);
    const montrer = (ev) => {
      const px = ev.clientX - s.getBoundingClientRect().left;
      const r = vus.reduce((a, b) => (Math.abs(x(b[0]) - px) < Math.abs(x(a[0]) - px) ? b : a));
      repere.setAttribute('x1', x(r[0]));
      repere.setAttribute('x2', x(r[0]));
      point.setAttribute('cx', x(r[0]));
      point.setAttribute('cy', y(r[1]));
      for (const e of [repere, point]) e.setAttribute('visibility', 'visible');
      bulle.hidden = false;
      bulle.textContent = jour(r[0]) + ' ' + heure(r[0]) + ' : ' + decrire(r);
      const large = bulle.offsetWidth;
      bulle.style.left = Math.max(0, Math.min(L - large, x(r[0]) - large / 2)) + 'px';
      bulle.style.top = y(r[1]) < 60 ? '100px' : '0';
    };
    s.addEventListener('pointermove', montrer);
    s.addEventListener('pointerdown', montrer);
    s.addEventListener('pointerleave', () => {
      bulle.hidden = true;
      for (const e of [repere, point]) e.setAttribute('visibility', 'hidden');
    });
  }

  async function charger() {
    try {
      const data = await (await fetch('/batterie')).json();
      if (!data.ok) throw new Error(data.message);
      releves = data.releves;
      const dernier = releves[releves.length - 1];
      if (dernier) {
        document.getElementById('bat-niveau').textContent = dernier[1] + ' %';
        document.getElementById('bat-detail').textContent = decrire(dernier).split(', ').slice(1).join(', ')
          + ' (' + jour(dernier[0]) + ' à ' + heure(dernier[0]) + ')';
      }
      statut.className = 'status';
      dessiner();
    } catch (err) {
      statut.className = 'status ko';
      statut.textContent = err.message || 'Impossible de contacter le serveur. Réessaie.';
    }
  }

  periode.addEventListener('change', dessiner);
  let largeur = 0;
  new ResizeObserver(() => {
    if (zone.clientWidth === largeur) return;
    largeur = zone.clientWidth;
    if (releves.length) dessiner();
  }).observe(zone);
  charger();
})();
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

/* ---------------------------------------------------- visuels manquants */

const LISTE_VISUELS = 'config/visuels_manquants.json'; // écrite par gmailpush
const TAILLE_MAX_VISUEL = 2 * 1024 * 1024;
const EXAMEN_MAX = 200; // produits vérifiés par requête (2 lectures R2 chacun)

async function lireListeVisuels(env) {
  const objet = await env.VISUELS.get(LISTE_VISUELS);
  return objet ? objet.json() : null;
}

async function dejaTraite(env, ean) {
  const [visuel, introuvable] = await Promise.all([
    env.VISUELS.head(`${ean}.png`), env.VISUELS.head(`introuvables/${ean}`),
  ]);
  return Boolean(visuel || introuvable);
}

/**
 * Photo dont l'adresse a été collée par l'utilisateur. Seulement le serveur
 * d'images de Courses U, sans suivre de redirection ; un refus est rendu tel
 * quel (la page propose alors d'ouvrir la photo dans le navigateur).
 */
async function photoCoursesU(request, url) {
  let adresse = null;
  try { adresse = new URL(url.searchParams.get('url')); } catch (err) { /* refusée ci-dessous */ }
  if (request.method !== 'GET' || !adresse || adresse.origin !== 'https://static.coursesu.com') {
    return json({ ok: false, message: 'Adresse de photo invalide.' }, 400);
  }
  const reponse = await fetch(adresse.href, {
    headers: { 'User-Agent': 'tableau-de-bord/1.0', Accept: 'image/*' }, redirect: 'manual',
  });
  const type = reponse.headers.get('content-type') || '';
  console.log(`photo Courses U : HTTP ${reponse.status} ${type}`);
  if (reponse.status !== 200 || !/^image\/(jpeg|png|webp|gif|avif)\b/.test(type)) {
    return json({ ok: false, message: `Courses U : HTTP ${reponse.status}` }, 502);
  }
  return new Response(reponse.body, {
    headers: { 'content-type': type, 'x-content-type-options': 'nosniff', 'cache-control': 'no-store' },
  });
}

/** Carte « Visuels manquants » : liste, ajout d'un visuel, produit introuvable. */
async function routeVisuels(request, env, url) {
  if (url.pathname === '/visuels/photo') return photoCoursesU(request, url);
  const liste = await lireListeVisuels(env);
  if (!liste) {
    return json({ ok: false, message: 'Liste pas encore prête : elle est calculée chaque soir à 22 h.' }, 503);
  }

  if (url.pathname === '/visuels/manquants') {
    if (request.method !== 'GET') return json({ ok: false, message: 'Méthode non autorisée.' }, 405);
    const entier = (nom, defaut) => Math.max(0, Number.parseInt(url.searchParams.get(nom), 10) || defaut);
    const nombre = Math.min(10, entier('nombre', 10));
    const debut = entier('depuis', 0);
    const produits = [];
    let i = debut;
    while (i < liste.length && produits.length < nombre && i - debut < EXAMEN_MAX) {
      const lot = liste.slice(i, i + nombre - produits.length);
      const traites = await Promise.all(lot.map(([ean]) => dejaTraite(env, ean)));
      lot.forEach(([ean, libelle], n) => { if (!traites[n]) produits.push({ ean, libelle }); });
      i += lot.length;
    }
    return json({ ok: true, produits, suite: i < liste.length ? i : null });
  }

  const demande = /^\/visuels\/(\d{13})(\.png|\/introuvable)$/.exec(url.pathname);
  if (!demande) return json({ ok: false, message: 'Adresse inconnue.' }, 404);
  if (request.method !== 'PUT') return json({ ok: false, message: 'Méthode non autorisée.' }, 405);
  const [, ean, action] = demande;
  // La page est ouverte : seuls les produits de la liste sont acceptés, et un
  // visuel existant n'est jamais remplacé.
  if (!liste.some(([e]) => e === ean)) return json({ ok: false, message: 'Produit hors liste.' }, 404);
  if (await env.VISUELS.head(`${ean}.png`)) {
    return json({ ok: false, message: 'Ce produit a déjà un visuel.' }, 409);
  }
  if (action === '.png') {
    if (Number(request.headers.get('content-length') || 0) > TAILLE_MAX_VISUEL) {
      return json({ ok: false, message: 'Image trop lourde.' }, 413);
    }
    const image = await request.arrayBuffer();
    if (image.byteLength > TAILLE_MAX_VISUEL
        || [...new Uint8Array(image.slice(0, 4))].join() !== '137,80,78,71') {
      return json({ ok: false, message: 'Image refusée.' }, 400);
    }
    await env.VISUELS.put(`${ean}.png`, image, { httpMetadata: { contentType: 'image/png' } });
  } else {
    await env.VISUELS.put(`introuvables/${ean}`, '');
  }
  journaliserClic(request, { file: 'visuels_manquants' }, { ean, action }, null, 'wf');
  return json({ ok: true });
}

/**
 * Trace de chaque clic sur un bouton « Lancer » : qui (adresse IP, appareil,
 * localisation approximative fournie par Cloudflare), quoi et le résultat.
 * Visible dans Cloudflare → Workers & Pages → wf / wf2 → Observability
 * (activé par [observability] dans wrangler.toml). Rien n'est écrit dans le
 * dépôt ni dans GitHub Actions.
 */
function journaliserClic(request, workflow, inputs, failureStatus, executant = 'github') {
  const cf = request.cf || {};
  console.log(
    JSON.stringify({
      evenement: 'lancement',
      workflow: workflow.file,
      parametres: inputs,
      executant,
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

      if (workflow.cheminTelephone) {
        const etat = await confierAuTelephone(env, workflow.cheminTelephone, built.inputs);
        const muet = etat === 'absent' ? await signalerMuet(env, workflow, built.inputs) : {};
        if (muet.action === 'reporte') {
          const suite = muet.suspendu ? 'relais GitHub suspendu' : `ou sur GitHub à ${muet.heure}`;
          journaliserClic(request, workflow, built.inputs, null, `reporté (${suite})`);
          return json({
            ok: true,
            message: `Le téléphone ne répond pas : ${workflow.label} sera lancé dès son retour `
              + `(${suite}) ⏳ — ${built.detail}.`,
          });
        }
        if (etat === 'accepte' || etat === 'incertain') {
          journaliserClic(request, workflow, built.inputs, null, `telephone (${etat})`);
          return etat === 'accepte'
            ? json({ ok: true, message: `${workflow.label} lancé sur le téléphone ✅ — ${built.detail}.` })
            : json({
              ok: false,
              message: `Le téléphone n'a pas confirmé la demande : vérifie ${workflow.aVerifier} avant de relancer.`,
            }, 502);
        }
      }

      const failureStatus = await dispatchWorkflow(
        workflow, { ...built.inputs, ...workflow.inputsGithub }, env.GH_TOKEN
      );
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

    if (url.pathname.startsWith('/visuels/') && env.VISUELS && !hiddenWorkflows(env).has('visuels_manquants')) {
      return routeVisuels(request, env, url);
    }

    if (url.pathname === '/relais-github' && !hiddenWorkflows(env).has('relais_github')) {
      return routeRelais(request, env);
    }

    if (url.pathname === '/batterie' && !hiddenWorkflows(env).has('batterie')) {
      return routeBatterie(request, env);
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
