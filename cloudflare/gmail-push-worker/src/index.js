/**
 * Worker "gmailpush" : lance aut_prep dès qu'un email arrive dans la boîte
 * Gmail, au lieu d'un run GitHub Actions toutes les minutes.
 *
 * Chaîne : Gmail (users.watch sur la boîte de réception) → Google Cloud
 * Pub/Sub (abonnement « push ») → POST /pubsub?token=… sur ce worker →
 * workflow_dispatch de auto_prepa.yml (force=true).
 *
 * Anti-doublon (Durable Object « Debounce », une seule instance partagée) :
 * traiter une commande fait lui-même bouger la boîte Gmail (archivage de
 * l'email, pose de labels…), ce qui génère de nouvelles notifications
 * Pub/Sub. Sans garde-fou, chacune déclenchait un run GitHub séparé — jusqu'à
 * 4 runs pour une seule commande, le groupe de concurrence du workflow se
 * contentant de les mettre en file (cancel-in-progress: false) sans les
 * annuler. Le Debounce :
 *  - ignore une notification dont le historyId est déjà couvert par le
 *    dernier historyId connu (écho d'une mutation faite par aut_prep
 *    lui-même, ou redistribution Pub/Sub d'un message déjà traité) ;
 *  - si un run est déjà en cours, mémorise seulement qu'il en faudra un
 *    autre une fois celui-ci terminé (« pending »), au lieu d'en dispatcher
 *    un par notification reçue pendant son exécution ;
 *  - à la fin du run (étape finale de auto_prepa.yml, POST
 *    /termine?token=…), dispatche le run « pending » s'il y en a un et
 *    avance le historyId connu.
 *
 * Garde-fou anti-blocage, à DEUX niveaux (un run qui ne signale jamais sa
 * fin — job planté, annulé — ne doit jamais laisser une commande bloquée
 * indéfiniment) :
 *  - passif : une notification reçue alors que l'état "en cours" a plus de
 *    DELAI_BLOCAGE_MS redémarre un cycle au lieu d'attendre ;
 *  - actif (alarme du Durable Object, posée à chaque démarrage de cycle) :
 *    se déclenche d'elle-même après DELAI_BLOCAGE_MS SANS dépendre de
 *    l'arrivée d'une notification suivante. Sans elle, une commande tombée
 *    pendant un cycle bloqué et mise "pending" restait bloquée pour de bon
 *    si aucun autre email n'arrivait derrière pour forcer une réévaluation
 *    (c'est ce qui s'est produit le 30/10/2026 : plus aucun run automatique
 *    entre 19h21 et 19h47 malgré des commandes tombées).
 *
 * Résultat : un seul run par commande dans le cas général, deux au plus
 * (le run utile + un run de vérification rapide qui ne trouve plus rien à
 * faire) si des échos arrivent pendant que le premier tourne encore.
 *
 * Exécutant principal : le téléphone, Note 10+ (facultatif, inactif tant que
 * le binding Workers VPC « TELEPHONE » n'est pas configuré : voir
 * telephone/README.md). Le téléphone est joint par un tunnel Cloudflare privé,
 * sans domaine ni adresse publique. Quand un run doit être lancé, le worker
 * l'envoie d'abord au téléphone (POST http://127.0.0.1:8787/lancer, en-tête
 * Authorization: Bearer RELAIS_TOKEN, mêmes paramètres que le
 * workflow_dispatch), qui l'accepte aussitôt (réponse 2xx) puis traite en
 * tâche de fond et signale sa fin par /termine, comme le workflow. GitHub
 * Actions reste le secours automatique :
 *  - si le téléphone n'a pas envoyé de battement (POST /battement?token=…,
 *    chaque minute) depuis DELAI_BATTEMENT_MS, on ne l'essaie même pas ;
 *  - s'il ne répond pas 2xx sous DELAI_REPONSE_RELAIS_MS, il est muet ;
 *  - le garde-fou anti-blocage (alarme) relance toujours sur GitHub : si un
 *    cycle confié au téléphone ne s'est jamais terminé, on ne le lui redonne pas.
 * Téléphone muet : GitHub attend selon la tâche (DELAIS). La demande est gardée
 * par le Debounce, rendue au téléphone à son premier battement, sinon lancée sur
 * GitHub à l'échéance ; un mail prévient (alerte_telephone.yml).
 * Sans aucune demande en attente, un mail part aussi après DELAI_SILENCE_MS sans
 * battement, une fois par coupure.
 * La carte « Relais GitHub » du worker wf suspend ce secours, sans limite ou
 * jusqu'à une heure donnée : toutes les demandes attendent alors le téléphone
 * (AGES_MAX). Les délais repartent de zéro à la fin de la suspension. Un échec
 * signalé par le téléphone (/secours…) est toujours repassé à GitHub.
 *
 * Déclencheurs planifiés (wrangler.toml) : anticipation du matin, routine
 * du soir et cumul de la semaine (PLANNING, directement sur le téléphone,
 * GitHub en secours) et renouvellement quotidien de la surveillance Gmail (gmail_watch.yml). Le filet de sécurité toutes les
 * 10 minutes est désactivé (cron retiré de wrangler.toml) mais reste géré
 * ici s'il est réactivé.
 */
const REPO = 'eNbMobile/auto_prepa';
const REF = 'main';

// Au-delà de ce délai sans /termine, un cycle "en cours" est considéré
// perdu (job planté, annulé...) : on ne reste pas bloqué indéfiniment. Le
// job GitHub a un timeout de 15 min ; on laisse une marge confortable.
const DELAI_BLOCAGE_MS = 20 * 60 * 1000;

// Téléphone considéré hors service sans battement depuis ce délai (il en envoie
// un par minute) : on passe directement par GitHub.
const DELAI_BATTEMENT_MS = 3 * 60 * 1000;
// Mail « téléphone hors ligne » sans battement depuis ce délai, même si aucune
// tâche ne l'attend (assez long pour ignorer un redémarrage).
const DELAI_SILENCE_MS = 15 * 60 * 1000;
// Historique de la batterie (carte « Batterie du téléphone » du worker wf).
const AGE_MAX_BATTERIE_MS = 7 * 24 * 60 * 60 * 1000;
// Adresse du relais vue depuis le tunnel (cloudflared tourne sur le téléphone).
const URL_TELEPHONE = 'http://127.0.0.1:8787/lancer';
// Le téléphone doit seulement accepter la demande (le traitement se fait ensuite
// en tâche de fond) : au-delà de ce délai, on bascule sur GitHub.
const DELAI_REPONSE_RELAIS_MS = 5000;
// true = secours GitHub actif (téléphone muet 5 s, sans battement, échec
// signalé par /secours, garde-fou de 20 min). false = tout passe par le
// téléphone, sans aucun secours (tests).
const SECOURS_GITHUB = true;

// Téléphone muet : attente avant GitHub et avant le mail d'alerte (absent = pas
// de mail). Ne pas ajouter de tâche sans délai : AUTRES s'applique.
const MINUTE_MS = 60 * 1000;
const DELAIS = {
  auto_prepa: { github: 15 * MINUTE_MS, mail: MINUTE_MS },
  anticipation_commandes: { github: 0 },
  controle_stocks: { github: 0, mail: 0 },
  calculer_stocks_insuffisants: { github: 0, mail: 0 },
};
const AUTRES = { github: 60 * MINUTE_MS, mail: MINUTE_MS };
const delais = (nom) => (Object.hasOwn(DELAIS, nom) ? DELAIS[nom] : AUTRES);
const LIBELLES = {
  auto_prepa: 'Préparation des commandes (aut_prep)',
  controle_stocks: 'Contrôle Stocks',
  calculer_stocks_insuffisants: 'Calculer Stocks Insuffisants',
  deplacer_commandes: 'Déplacer commandes',
  manquants: 'Manquants',
  routine_soir: 'Routine du soir',
  collecte_ean: 'Collecte des EAN',
  cumul_ventes_semaine: 'Cumul des ventes de la semaine',
  ajouter_nomenclature: 'Ajouter nomenclature',
};
// Demande trop vieille pour être utile, comme AGE_MAX_TACHE_S de relais_telephone.py.
const HEURE_MS = 60 * MINUTE_MS;
const AGES_MAX = {
  anticipation_commandes: 6 * HEURE_MS,
  calculer_stocks_insuffisants: 6 * HEURE_MS,
  controle_stocks: 6 * HEURE_MS,
  routine_soir: 12 * HEURE_MS,
};
const libelle = (nom) => LIBELLES[nom] || nom;
const heureParis = (instant) => new Intl.DateTimeFormat('fr-FR', {
  timeZone: 'Europe/Paris', hour: '2-digit', minute: '2-digit',
}).format(new Date(instant));
const dateParis = (instant) => new Intl.DateTimeFormat('fr-FR', {
  timeZone: 'Europe/Paris', day: '2-digit', month: '2-digit', year: 'numeric',
}).format(new Date(instant));

/** Demande reportée devenue inutile ? Le jour du contrôle (« hier ») change à minuit. */
function perimee({ nom, recu }, now) {
  return now - recu > (AGES_MAX[nom] || 72 * HEURE_MS)
    || (nom === 'controle_stocks' && dateParis(now) !== dateParis(recu));
}

/** Paramètres d'une demande au moment de la lancer, si elle a passé minuit. */
function fixerRetard({ nom, inputs, recu }, now) {
  if (dateParis(now) === dateParis(recu)) return inputs;
  if (nom === 'anticipation_commandes' && !inputs.date) return { ...inputs, date: dateParis(recu) };
  // Sans l'étape 3 (livraisons du jour), qui porterait sur le mauvais jour.
  if (nom === 'routine_soir' && !inputs.date) {
    return { ...inputs, date: dateParis(recu), etapes: inputs.etapes || '1,2,4,5,6' };
  }
  if (nom === 'calculer_stocks_insuffisants' && !inputs.dates) {
    const [j, m, a] = dateParis(recu).split('/').map(Number);
    const dates = [...Array(8).keys()].map((n) => dateParis(Date.UTC(a, m - 1, j + n, 12)));
    return { ...inputs, dates: dates.join(' ') };
  }
  return inputs;
}

/** Paramètres d'une demande reportée dont le jour est fixé dès sa réception. */
function fixerJour(nom, inputs, now) {
  if (inputs.date) return inputs;
  // Comme fixer_jour() de relais_telephone.py.
  if (nom === 'cumul_ventes_semaine') return { ...inputs, date: dateParis(now - 6 * 60 * MINUTE_MS) };
  if (nom === 'deplacer_commandes') {
    const ecart = { "aujourd'hui": 0, demain: 1, 'après-demain': 2 }[inputs.jour];
    // Midi UTC : ajouter des jours reste juste aux changements d'heure.
    const [j, m, a] = dateParis(now).split('/').map(Number);
    if (ecart !== undefined) return { ...inputs, date: dateParis(Date.UTC(a, m - 1, j + ecart, 12)) };
  }
  return inputs;
}

// Tâches que le téléphone sait exécuter (relais_telephone.py, TACHES) : même
// nom que leur workflow GitHub.
const TACHES = new Set([
  'routine_soir', 'ajouter_nomenclature', 'calculer_stocks_insuffisants',
  'cumul_ventes_semaine', 'manquants', 'anticipation_commandes', 'collecte_ean',
]);

// Tâches lancées à heure fixe, heure de Paris (jours : 0 = dimanche).
// surveiller : tâche urgente, reprise par GitHub si le téléphone lâche en route.
// Réservé aux tâches sans risque de doublon : l'anticipation vide son brouillon
// une fois le mail parti, un second passage n'envoie rien.
const CRONS_PLANNING = ['59 2-4 * * *', '0 19-22 * * *'];
const PLANNING = [
  { nom: 'anticipation_commandes', jours: [1, 2, 3, 4, 5], heure: 5, surveiller: true },
  { nom: 'anticipation_commandes', jours: [6], heure: 4, surveiller: true },
  { nom: 'routine_soir', jours: [1, 2, 3, 4, 5, 6], heure: 21 },
  { nom: 'collecte_ean', jours: [0, 1, 2, 3, 4, 5, 6], heure: 22 },
  { nom: 'cumul_ventes_semaine', jours: [0], heure: 23 },
];
// Jours où l'anticipation suit exceptionnellement l'horaire du samedi (4 h 59) ;
// mêmes dates que HORAIRE_SAMEDI de jours_fermes.py.
const HORAIRE_SAMEDI = ['30/12/2026'];
const PAUSE_ESSAIS_MS = 10 * 1000;
const PAUSE_SURVEILLANCE_MS = 30 * 1000; // 20 fois, soit 10 min au plus
// Tant que l'ancien cronjob externe n'est pas désactivé, la même tâche arrive
// deux fois à quelques secondes d'écart : la seconde est ignorée.
const DELAI_DOUBLON_MS = 5 * 60 * 1000;

const pause = (ms) => new Promise((suite) => setTimeout(suite, ms));

/** Heure prévue d'un cron du planning, à la minute pile : scheduledTime peut ne
 *  pas être arrondi, et le numéro de la demande doit être celui du téléphone
 *  (lancer_planning de relais_telephone.py), qui l'ignore s'il l'a déjà faite. */
function heurePrevue(cron, instant) {
  const minute = parseInt(cron, 10) * MINUTE_MS;
  return Math.floor((instant - minute) / HEURE_MS) * HEURE_MS + minute;
}

/** Tâches du planning à lancer à cet instant (été comme hiver). */
function tachesPrevues(instant) {
  const paris = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Europe/Paris', weekday: 'short', hour: '2-digit', hourCycle: 'h23',
  }).formatToParts(new Date(instant));
  const lire = (type) => paris.find((p) => p.type === type).value;
  const jour = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'].indexOf(lire('weekday'));
  const jourDe = (nom) => (nom === 'anticipation_commandes'
    && HORAIRE_SAMEDI.includes(dateParis(instant)) ? 6 : jour);
  return PLANNING.filter((t) => t.heure === Number(lire('hour')) && t.jours.includes(jourDe(t.nom)))
    .map((t) => t.nom);
}

/** Vrai quand le téléphone a fini la tâche (ou l'a repassée à GitHub), faux
 *  s'il est muet 2 min ou n'a pas fini en 10 min. */
async function tacheFinie(env, id) {
  let muet = 0;
  for (let tour = 0; tour < 20 && muet < 4; tour++) {
    await pause(PAUSE_SURVEILLANCE_MS);
    try {
      const reponse = await Promise.race([
        new Promise((_, refus) => setTimeout(() => refus(new Error('délai')), DELAI_REPONSE_RELAIS_MS)),
        env.TELEPHONE.fetch(URL_TELEPHONE.replace('/lancer', `/etat/${id}`), {
          headers: { Authorization: `Bearer ${env.RELAIS_TOKEN || ''}` },
        }),
      ]);
      if (reponse.status === 200) return true;
      muet = reponse.status === 202 ? 0 : muet + 1;
    } catch {
      muet += 1;
    }
  }
  return false;
}

const surveillee = (nom) => PLANNING.some((t) => t.nom === nom && t.surveiller);

/** Vrai si la tâche n'a pas déjà été lancée par l'autre déclencheur (planning ou cronjob).
 *  Une tâche surveillée passe toujours : un second passage n'envoie rien. */
async function prendre(env, nom, id) {
  if (surveillee(nom)) return true;
  try {
    return (await (await debounce(env).fetch('https://debounce/prendre', {
      method: 'POST', body: JSON.stringify({ nom, id }),
    })).json()).libre;
  } catch {
    return true;
  }
}

/**
 * Lance une tâche du planning sur le téléphone ; sur GitHub seulement s'il ne
 * la prend pas, après l'attente prévue pour elle (DELAIS).
 */
async function lancerPlanifiee(env, nom, instant) {
  const id = `cron-${nom}-${instant}`;
  if (!(await prendre(env, nom, id))) {
    console.log(`${nom} : déjà lancé par le cronjob externe`);
    return;
  }
  let etat;
  for (let essai = 0; essai < 8; essai++) {
    if (essai) await pause(PAUSE_ESSAIS_MS);
    etat = await confierTache(env, nom, {}, id);
    console.log(`${nom} (planning) proposé au téléphone : ${etat}`);
    if (etat === 'accepte') {
      if (!surveillee(nom) || await tacheFinie(env, id)) return;
      console.log(`${nom} : pas terminé sur le téléphone`);
    }
    // « incertain » : le téléphone a peut-être la tâche, insister pour le savoir ;
    // inutile si elle est reportée (même identifiant, jamais prise deux fois).
    if (etat !== 'incertain' || delais(nom).github) break;
  }
  if (etat !== 'refuse') {
    const { action } = await signalerMuet(env, { nom, chemin: `/tache/${nom}`, inputs: {}, id });
    console.log(`${nom} (planning) : téléphone muet → ${action}`);
    if (action !== 'github') return;
  }
  for (let essai = 0; essai < 5; essai++) {
    if (essai) await pause(3 * PAUSE_ESSAIS_MS);
    const ok = await lancer(env, `${nom}.yml`, { secours: 'true' }).catch(() => false);
    console.log(`${nom} (planning) → GitHub : ${ok ? 'ok' : 'échec'}`);
    if (ok) return;
  }
  throw new Error(`${nom} : ni le téléphone ni GitHub`);
}

/**
 * Propose une tâche au téléphone, pour le workflow GitHub du même nom
 * (confier_telephone.py), qui l'exécute lui-même si la réponse n'est pas
 * « accepte ». Le même identifiant peut être renvoyé sans risque de doublon :
 * le téléphone ignore une demande déjà prise.
 */
async function confierTache(env, nom, inputs, identifiant) {
  return proposer(env, `/tache/${nom}`, inputs, identifiant);
}

async function proposer(env, chemin, inputs, identifiant) {
  if (!env.TELEPHONE) return 'refuse';
  const base = URL_TELEPHONE.replace('/lancer', '');
  const appel = (chemin, options) => Promise.race([
    new Promise((_, refus) => setTimeout(() => refus(new Error('délai')), DELAI_REPONSE_RELAIS_MS)),
    env.TELEPHONE.fetch(base + chemin, options),
  ]);
  try {
    if (!(await appel('/sante')).ok) return 'absent';
  } catch {
    return 'absent';
  }
  try {
    const reponse = await appel(chemin, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${env.RELAIS_TOKEN || ''}`,
        'Content-Type': 'application/json',
        'X-Demande': identifiant,
        // Livrée plus tard (téléphone gelé), le téléphone la refuse.
        'X-Expire': String((Date.now() + DELAI_REPONSE_RELAIS_MS) / 1000),
      },
      body: JSON.stringify(inputs),
    });
    if (reponse.ok) return 'accepte';
    return reponse.status < 500 ? 'refuse' : 'incertain';
  } catch {
    return 'incertain';
  }
}

/** Mail « le téléphone ne répond pas » (dépôt public : jamais de paramètre de la demande). */
async function alerter(env, noms, suite) {
  const taches = [...new Set(noms.map(libelle))].join(', ');
  const ok = await lancer(env, 'alerte_telephone.yml', { taches, suite }).catch(() => false);
  console.log(`mail d'alerte (${taches || 'hors ligne'}) : ${ok ? 'demandé' : 'échec'}`);
  return ok;
}

/** Téléphone muet : { action: 'github' | 'reporte', heure, suspendu }. */
async function signalerMuet(env, demande) {
  try {
    return await (await debounce(env).fetch('https://debounce/muet', {
      method: 'POST', body: JSON.stringify(demande),
    })).json();
  } catch {
    return { action: 'github' };
  }
}

async function lancer(env, fichier, inputs) {
  const reponse = await fetch(
    `https://api.github.com/repos/${REPO}/actions/workflows/${fichier}/dispatches`,
    {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${env.GH_TOKEN}`,
        Accept: 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
        'User-Agent': 'enbmobile-gmailpush-worker',
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ ref: REF, inputs }),
    }
  );
  if (reponse.status === 204) return true;
  console.log(`dispatch ${fichier} : HTTP ${reponse.status} ${await reponse.text()}`);
  return false;
}

/**
 * Lance un run aut_prep : d'abord sur le téléphone s'il est configuré et
 * vivant, sinon sur GitHub Actions.
 * Renvoie { ok, executant } où executant vaut 'telephone' ou 'github'.
 * Téléphone muet : { ok: true, reporte: true }, rien n'est lancé et l'appelant
 * doit reporter le run (Debounce.reporter).
 */
async function declencher(env, inputs, { battement }) {
  const vivant = battement && (Date.now() - battement) < DELAI_BATTEMENT_MS;
  if (env.TELEPHONE && (vivant || !SECOURS_GITHUB)) {
    try {
      const delai = new Promise((_, refus) => setTimeout(
        () => refus(Object.assign(new Error('délai'), { name: 'TimeoutError' })),
        DELAI_REPONSE_RELAIS_MS));
      const reponse = await Promise.race([delai, env.TELEPHONE.fetch(URL_TELEPHONE, {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${env.RELAIS_TOKEN || ''}`,
          'Content-Type': 'application/json',
        },
        body: JSON.stringify(inputs),
      })]);
      if (reponse.ok) return { ok: true, executant: 'telephone' };
      console.log(`téléphone : HTTP ${reponse.status}`);
    } catch (err) {
      console.log(`téléphone injoignable (${err && err.name})`);
    }
    if (!SECOURS_GITHUB) {
      console.log('secours GitHub suspendu (tests) : demande non relancée');
      return { ok: true, executant: 'telephone (muet, sans secours)' };
    }
  }
  if (env.TELEPHONE) {
    console.log('téléphone muet : run reporté');
    return { ok: true, executant: 'aucun', reporte: true };
  }
  return { ok: await lancer(env, 'auto_prepa.yml', inputs), executant: 'github' };
}

/** declencher() depuis le worker : un run reporté est mémorisé par le Debounce. */
async function declencherOuReporter(env, inputs, decision) {
  const resultat = await declencher(env, inputs, decision);
  if (resultat.reporte) await debounce(env).fetch('https://debounce/reporter', { method: 'POST' });
  return resultat;
}

/** Comparaison à temps constant (le jeton est le seul contrôle d'accès). */
function memeJeton(a, b) {
  if (typeof a !== 'string' || typeof b !== 'string' || !b || a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

/**
 * Durable Object : une seule instance (id fixe "unique"), état partagé entre
 * toutes les requêtes /pubsub et /termine, et son alarme. L'exécution d'un
 * Durable Object est sérialisée (une requête/alarme à la fois), ce qui
 * évite toute course entre deux notifications Pub/Sub reçues en même temps.
 */
export class Debounce {
  constructor(ctx, env) {
    this.ctx = ctx;
    this.env = env;
  }

  async etat() {
    const [lastHistoryId, inFlight, pending, startedAt, battement, suspendu, reporte] = await Promise.all([
      this.ctx.storage.get('lastHistoryId'),
      this.ctx.storage.get('inFlight'),
      this.ctx.storage.get('pending'),
      this.ctx.storage.get('startedAt'),
      this.ctx.storage.get('battement'),
      this.ctx.storage.get('suspendu'),
      this.ctx.storage.get('reporte'),
    ]);
    return {
      lastHistoryId: lastHistoryId ?? null,
      inFlight: inFlight ?? false,
      pending: pending ?? false,
      startedAt: startedAt ?? 0,
      battement: battement ?? 0,
      // Secours GitHub suspendu (carte du worker wf) : false, true, ou heure de fin.
      suspendu: suspendu === true || suspendu > Date.now(),
      finSuspension: typeof suspendu === 'number' ? suspendu : null,
      // Run à lancer au retour du téléphone : { mail, github }, heures prévues
      // (mail à null : envoyé). true : ancien format, sans échéance.
      reporte: reporte === true ? { mail: null, github: 0 } : (reporte || null),
    };
  }

  /** Démarre (ou relance) un cycle "run en cours" et arme le garde-fou actif. */
  async demarrer(now) {
    await this.ctx.storage.put({ inFlight: true, pending: false, reporte: null, startedAt: now });
    await this.programmer();
  }

  /** Termine le cycle courant (plus rien en attente) et désarme le garde-fou. */
  async arreter() {
    await this.ctx.storage.put('inFlight', false);
    await this.programmer();
  }

  /** Run non lancé (téléphone muet) : à reprendre à son retour ou à l'échéance.
   *  `reporte` : échéances d'origine, quand un nouvel essai a échoué. */
  async reporter(reporte) {
    const now = Date.now();
    const { mail, github } = delais('auto_prepa');
    await this.ctx.storage.put({
      pending: false, reporte: reporte || { mail: now + mail, github: now + github },
    });
    await this.arreter();
  }

  /** Demandes en attente du téléphone : [clé, { nom, chemin, inputs, id, recu, mail, github }]. */
  async attentes() {
    // Sans `recu` : demande enregistrée par une version précédente.
    return [...await this.ctx.storage.list({ prefix: 'attente:' })]
      .map(([cle, a]) => [cle, { ...a, recu: a.recu ?? a.github - AUTRES.github }]);
  }

  /** Ajoute les relevés [heure ms, niveau, branché, température] reçus avec un
   *  battement. Un relevé renvoyé (réponse perdue) remplace le même ; un relevé
   *  illisible est ignoré : il ne doit jamais faire échouer le battement. */
  async noterBatterie(releves, now) {
    const valides = (Array.isArray(releves) ? releves : []).filter((r) => Array.isArray(r)
      && Number.isInteger(r[0]) && r[0] <= now + 5 * MINUTE_MS
      && Number.isInteger(r[1]) && r[1] >= 0 && r[1] <= 100
      && typeof r[2] === 'boolean' && Number.isFinite(r[3]));
    if (!valides.length) return;
    const tous = new Map([...(await this.ctx.storage.get('batterie')) || [], ...valides]
      .map((r) => [r[0], r.slice(0, 4)]));
    await this.ctx.storage.put('batterie', [...tous.values()]
      .filter((r) => r[0] > now - AGE_MAX_BATTERIE_MS).sort((a, b) => a[0] - b[0]).slice(-1000));
  }

  /** Heure du mail « hors ligne », ou null (déjà envoyé, suspendu, jamais vu).
   *  `silence` : 'envoye', ou heure du nouvel essai ; effacé au battement. */
  async echeanceSilence({ battement, suspendu }) {
    const silence = await this.ctx.storage.get('silence');
    if (!battement || suspendu || silence === 'envoye') return null;
    return silence ?? battement + DELAI_SILENCE_MS;
  }

  async verifierSilence() {
    const e = await this.etat();
    const echeance = await this.echeanceSilence(e);
    if (echeance === null || Date.now() < echeance) return;
    const ok = await alerter(this.env, [], `Dernier signe de vie : le ${dateParis(e.battement)} à `
      + `${heureParis(e.battement)}. GitHub prend le relais des tâches en attendant son retour.`);
    await this.ctx.storage.put('silence', ok ? 'envoye' : Date.now() + DELAI_SILENCE_MS);
  }

  /** Règle l'unique alarme sur la prochaine échéance (garde-fou, mail, GitHub). */
  async programmer() {
    const e = await this.etat();
    const echeances = [];
    if (e.finSuspension) echeances.push(e.finSuspension);
    if (e.inFlight) echeances.push(e.startedAt + DELAI_BLOCAGE_MS);
    else if (e.reporte && !e.suspendu) echeances.push(e.reporte.mail ?? e.reporte.github, e.reporte.github);
    for (const [, a] of e.suspendu ? [] : await this.attentes()) {
      echeances.push(a.github, a.mail ?? a.github);
    }
    const silence = await this.echeanceSilence(e);
    if (silence !== null) echeances.push(silence);
    if (echeances.length) await this.ctx.storage.setAlarm(Math.max(Date.now(), Math.min(...echeances)));
    else await this.ctx.storage.deleteAlarm();
  }

  /** Demande que le téléphone muet n'a pas prise : GitHub tout de suite, ou attente. */
  async muet({ nom, chemin, inputs, id }, { suspendu, finSuspension }) {
    const now = Date.now();
    const regle = delais(nom);
    if (!regle.github && !suspendu) {
      if (regle.mail !== undefined) await alerter(this.env, [nom], 'GitHub prend le relais tout de suite.');
      return { action: 'github' };
    }
    // GitHub n'accepte que du texte (toJSON(inputs) garde booléens et null).
    const textes = Object.entries(inputs || {}).filter(([, v]) => v != null).map(([c, v]) => [c, String(v)]);
    const fixes = fixerJour(nom, Object.fromEntries(textes), now);
    // Même demande déjà en attente (bouton recliqué) : une seule exécution.
    const deja = (await this.attentes()).find(([, a]) => a.nom === nom
      && JSON.stringify(a.inputs) === JSON.stringify(fixes)
      && dateParis(a.recu) === dateParis(now));
    const attente = deja ? deja[1] : {
      nom, chemin, inputs: fixes, id: id || crypto.randomUUID(),
      recu: now, mail: regle.mail === undefined ? null : now + regle.mail, github: now + regle.github,
    };
    if (!deja) {
      await this.ctx.storage.put(`attente:${attente.id}`, attente);
      await this.programmer();
    }
    if (suspendu) return { action: 'reporte', suspendu, fin: finSuspension };
    return { action: 'reporte', heure: heureParis(attente.github) };
  }

  /** Relais de nouveau actif : le téléphone a tout le délai prévu pour revenir. */
  async finirSuspension() {
    const now = Date.now();
    await this.ctx.storage.put('suspendu', false);
    const { reporte } = await this.etat();
    const nouvelles = (nom) => {
      const { mail, github } = delais(nom);
      return { mail: mail === undefined ? null : now + mail, github: now + github };
    };
    if (reporte) await this.ctx.storage.put('reporte', nouvelles('auto_prepa'));
    for (const [cle, a] of await this.attentes()) {
      await this.ctx.storage.put(cle, { ...a, ...nouvelles(a.nom) });
    }
    console.log('relais GitHub actif');
  }

  /** Lance sur GitHub une demande en attente, déjà retirée de la file. */
  async passerAGithub(cle, a) {
    const now = Date.now();
    const secours = a.chemin.startsWith('/tache/') ? { secours: 'true' } : {};
    const ok = await lancer(this.env, `${a.nom}.yml`, { ...fixerRetard(a, now), ...secours }).catch(() => false);
    console.log(`${a.nom} reporté → GitHub : ${ok ? 'ok' : 'échec'}`);
    if (!ok) await this.ctx.storage.put(cle, { ...a, mail: null, github: now + MINUTE_MS });
  }

  /** Téléphone de retour : lui rend ce qui l'attend. S'arrête s'il est encore muet. */
  async rendreAuTelephone() {
    const e = await this.etat();
    if (e.reporte && !e.inFlight) {
      await this.demarrer(Date.now());   // les emails reçus d'ici là relanceront un run
      const { ok, reporte } = await declencher(this.env, {
        force: 'true', source: 'gmail-relance', trace: 'téléphone de retour : run reporté',
      }, e);
      if (reporte || !ok) return this.reporter(e.reporte);
      console.log('téléphone de retour → run reporté lancé');
    }
    for (const [cle, a] of await this.attentes()) {
      // Retirée avant l'essai : jamais proposée deux fois en même temps.
      if (!await this.ctx.storage.delete(cle)) continue;
      if (perimee(a, Date.now())) {
        console.log(`${a.nom} : demande trop ancienne, abandonnée`);
        continue;
      }
      const etat = await proposer(this.env, a.chemin, fixerRetard(a, Date.now()), a.id);
      console.log(`${a.nom} reporté, proposé au téléphone : ${etat}`);
      if (etat === 'refuse') {
        await this.passerAGithub(cle, a);
      } else if (etat === 'incertain' && !a.chemin.startsWith('/tache/')) {
        // Sans identifiant côté téléphone, la rejouer pourrait l'appliquer deux fois.
        await alerter(this.env, [a.nom], "Le téléphone n'a pas confirmé la demande : "
          + "vérifie si elle a été faite avant de la relancer. GitHub ne la reprendra pas.");
      } else if (etat !== 'accepte') {
        await this.ctx.storage.put(cle, a);
        return;
      }
    }
  }

  /** Échéances passées : lancement sur GitHub, puis un seul mail pour les autres. */
  async traiterEcheances() {
    const now = Date.now();
    const e = await this.etat();
    const alertes = [];
    if (e.reporte && !e.inFlight && !e.suspendu) {
      if (now >= e.reporte.github) {
        await this.demarrer(now);
        const ok = await lancer(this.env, 'auto_prepa.yml', {
          force: 'true', source: 'gmail-relance', trace: 'téléphone muet : run reporté',
        }).catch(() => false);
        console.log(`aut_prep : téléphone toujours muet → GitHub : ${ok ? 'ok' : 'échec'}`);
        if (!ok) await this.reporter({ mail: null, github: now + MINUTE_MS });
      } else if (e.reporte.mail !== null && now >= e.reporte.mail) {
        alertes.push({ nom: 'auto_prepa', github: e.reporte.github });
        await this.ctx.storage.put('reporte', { ...e.reporte, mail: null });
      }
    }
    for (const [cle, a] of e.suspendu ? [] : await this.attentes()) {
      if (now >= a.github) {
        if (!await this.ctx.storage.delete(cle)) continue;
        if (perimee(a, now)) {
          console.log(`${a.nom} : demande trop ancienne, abandonnée`);
          continue;
        }
        if (a.mail !== null) await alerter(this.env, [a.nom], 'GitHub prend le relais tout de suite.');
        await this.passerAGithub(cle, a);
      } else if (a.mail !== null && now >= a.mail) {
        alertes.push(a);
        await this.ctx.storage.put(cle, { ...a, mail: null });
      }
    }
    if (alertes.length) {
      await alerter(this.env, alertes.map((a) => a.nom), 'Sans retour du téléphone, GitHub prendra le relais : '
        + alertes.map((a) => `${libelle(a.nom)} à ${heureParis(a.github)}`).join(', ') + '.');
    }
  }

  async fetch(request) {
    const url = new URL(request.url);
    const now = Date.now();
    const e = await this.etat();

    if (url.pathname === '/pubsub') {
      const { historyId } = await request.json();

      if (historyId != null && e.lastHistoryId != null && historyId <= e.lastHistoryId) {
        return Response.json({ action: 'ignore', lastHistoryId: e.lastHistoryId });
      }

      const bloque = e.inFlight && (now - e.startedAt) < DELAI_BLOCAGE_MS;
      if (bloque) {
        await this.ctx.storage.put('pending', true);
        return Response.json({ action: 'attente' });
      }

      // Un run attend déjà le téléphone : il traitera aussi cet email.
      if (e.reporte) return Response.json({ action: 'attente' });

      await this.demarrer(now);
      return Response.json({ action: 'lancer', battement: e.battement });
    }

    if (url.pathname === '/prendre') {
      const { nom, id } = await request.json();
      const planifiee = (n) => n.startsWith('cron-');
      const vue = await this.ctx.storage.get(`prise:${nom}`);
      if (vue && now - vue.quand < DELAI_DOUBLON_MS && planifiee(vue.id) !== planifiee(id)) {
        return Response.json({ libre: false });
      }
      await this.ctx.storage.put(`prise:${nom}`, { id, quand: now });
      return Response.json({ libre: true });
    }

    if (url.pathname === '/battement') {
      await this.ctx.storage.put('battement', now);
      await this.ctx.storage.delete('silence');
      const corps = await request.json().catch(() => null);
      await this.noterBatterie(corps && corps.batterie, now);
      if ((e.reporte && !e.inFlight) || (await this.attentes()).length) {
        await this.ctx.storage.put('retour', true);
        await this.ctx.storage.setAlarm(now);
      } else if (await this.ctx.storage.getAlarm() === null) {
        await this.programmer();   // l'alarme se recale ensuite d'elle-même
      }
      return Response.json({ action: 'ok' });
    }

    if (url.pathname === '/batterie') {
      return Response.json(await this.ctx.storage.get('batterie') || []);
    }

    if (url.pathname === '/reporter') {
      await this.reporter();
      return Response.json({ action: 'ok' });
    }

    // Téléphone muet, signalé par ce worker ou par wf / wf2 (cartes).
    if (url.pathname === '/muet') {
      return Response.json(await this.muet(await request.json(), e));
    }

    // Carte « Relais GitHub » (worker wf) : GET = état, POST { suspendu, fin } =
    // réglage (fin : heure de reprise en ms, ou null).
    if (url.pathname === '/relais') {
      if (request.method === 'POST') {
        const { suspendu, fin } = await request.json();
        if (suspendu) {
          await this.ctx.storage.put('suspendu', fin || true);
          console.log(`relais GitHub suspendu ${fin ? `jusqu'à ${heureParis(fin)}` : 'sans limite'}`);
        } else if (e.suspendu) {
          await this.finirSuspension();
        }
        await this.programmer();
      }
      const { suspendu, finSuspension } = await this.etat();
      return Response.json({ suspendu, fin: suspendu ? finSuspension : null });
    }

    if (url.pathname === '/termine') {
      const { historyId } = await request.json().catch(() => ({}));
      if (historyId != null && (e.lastHistoryId == null || historyId > e.lastHistoryId)) {
        await this.ctx.storage.put('lastHistoryId', historyId);
      }
      if (e.pending) {
        await this.demarrer(now);
        return Response.json({ action: 'relancer', battement: e.battement });
      }
      await this.arreter();
      return Response.json({ action: 'rien' });
    }

    return new Response('Not found', { status: 404 });
  }

  /**
   * Garde-fou actif : posé par demarrer() pour DELAI_BLOCAGE_MS plus tard.
   * Se déclenche tout seul, sans dépendre d'une notification Pub/Sub
   * suivante — sinon une commande mise "pending" pendant un cycle resté
   * bloqué (job planté, annulé) n'était jamais relancée s'il n'arrivait
   * plus d'email derrière pour forcer une réévaluation de l'état.
   */
  async alarm() {
    const { suspendu, finSuspension } = await this.etat();
    if (finSuspension && !suspendu) await this.finirSuspension();
    if (await this.ctx.storage.get('retour')) {
      await this.ctx.storage.delete('retour');
      await this.rendreAuTelephone();
    }
    await this.traiterEcheances();
    await this.gardeFou();
    await this.verifierSilence();
    await this.programmer();
  }

  async gardeFou() {
    const now = Date.now();
    const e = await this.etat();
    if (!e.inFlight || now < e.startedAt + DELAI_BLOCAGE_MS) return;
    if (e.pending) {
      console.log('garde-fou (alarme) : notification en attente jamais traitée → relance automatique');
      await this.demarrer(now);
      const inputs = {
        force: 'true', source: 'gmail-alarme',
        trace: 'garde-fou anti-blocage (20 min) : relance automatique sans notification',
      };
      if (SECOURS_GITHUB && !e.suspendu) await lancer(this.env, 'auto_prepa.yml', inputs);
      else if ((await declencher(this.env, inputs, e)).reporte) await this.reporter();
    } else {
      console.log('garde-fou (alarme) : cycle périmé sans rien en attente → état remis à zéro');
      await this.arreter();
    }
  }
}

function debounce(env) {
  const id = env.DEBOUNCE.idFromName('unique');
  return env.DEBOUNCE.get(id);
}

// Même requête dans alerte_r2.py (secours GitHub).
const REQUETE_R2 = `
query($compte: String!, $debut: Time!, $fin: Time!) {
  viewer {
    accounts(filter: {accountTag: $compte}) {
      r2OperationsAdaptiveGroups(limit: 10000,
          filter: {datetime_geq: $debut, datetime_leq: $fin}) {
        sum { requests }
        dimensions { actionType }
      }
      r2StorageAdaptiveGroups(limit: 10000,
          filter: {datetime_geq: $debut, datetime_leq: $fin}) {
        max { payloadSize metadataSize }
        dimensions { bucketName }
      }
    }
  }
}
`;

const TAILLE_MAX_VISUEL = 2 * 1024 * 1024; // un visuel de 400 px fait 100 à 200 Ko

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (!memeJeton(url.searchParams.get('token') || '', env.PUBSUB_TOKEN || '')) {
      return new Response('Forbidden', { status: 403 });
    }

    if (url.pathname === '/pubsub') {
      if (request.method !== 'POST') return new Response('Method not allowed', { status: 405 });
      let corps;
      try {
        corps = await request.json();
      } catch {
        return new Response('Bad request', { status: 400 });
      }
      if (!corps || !corps.message) return new Response('Bad request', { status: 400 });

      // Trace de chaque notification (logs Cloudflare, privés) : publishTime
      // très antérieur à l'heure de réception = message redistribué par
      // Pub/Sub, pas un nouvel événement Gmail — le historyId (ci-dessous)
      // s'en charge de toute façon via le Debounce.
      let historyId = null;
      try {
        const brut = JSON.parse(atob(corps.message.data || '')).historyId;
        if (brut != null) historyId = Number(brut);
      } catch {}
      const trace = `notification ${corps.message.messageId || corps.message.message_id || '?'} ` +
        `publiée ${corps.message.publishTime || corps.message.publish_time || '?'} ` +
        `historyId ${historyId ?? '?'} tentative ${corps.deliveryAttempt || '?'}`;

      const decision = await (await debounce(env).fetch('https://debounce/pubsub', {
        method: 'POST',
        body: JSON.stringify({ historyId }),
      })).json();

      if (decision.action !== 'lancer') {
        console.log(`${trace} → ${decision.action}`);
        return new Response(null, { status: 204 });
      }

      // trace : heures de publication Pub/Sub et de réception par le worker,
      // affichées par le run pour découper le délai de notification.
      const publie = corps.message.publishTime || corps.message.publish_time || '?';
      const recu = new Date().toISOString();
      const { ok, executant, reporte } = await declencherOuReporter(env, {
        force: 'true', source: 'gmail',
        trace: `publiée ${publie.slice(11, 23)} | reçue par le worker ${recu.slice(11, 23)}`,
      }, decision);
      console.log(`${trace} → ${reporte ? 'run reporté' : ok ? `run lancé (${executant})` : 'échec du lancement'}`);
      return new Response(null, { status: ok ? 204 : 502 });
    }

    // Appelé par la dernière étape de auto_prepa.yml (if: always()) : libère
    // le cycle "en cours" côté Debounce, et relance immédiatement un run si
    // des notifications sont arrivées pendant celui qui vient de se terminer.
    if (url.pathname === '/termine') {
      if (request.method !== 'POST') return new Response('Method not allowed', { status: 405 });
      let corps = {};
      try { corps = await request.json(); } catch {}
      const historyId = corps && corps.historyId != null ? Number(corps.historyId) : null;

      const decision = await (await debounce(env).fetch('https://debounce/termine', {
        method: 'POST',
        body: JSON.stringify({ historyId }),
      })).json();

      if (decision.action === 'relancer') {
        const { ok, executant } = await declencherOuReporter(env, {
          force: 'true', source: 'gmail-relance',
          trace: 'notification(s) reçue(s) pendant le run précédent',
        }, decision);
        console.log(`fin de run (historyId ${historyId ?? '?'}) → relance : ${ok ? `ok (${executant})` : 'échec'}`);
        return new Response(null, { status: ok ? 204 : 502 });
      }
      console.log(`fin de run (historyId ${historyId ?? '?'}) → ${decision.action}`);
      return new Response(null, { status: 204 });
    }

    // Secours demandé par le téléphone quand un run y a échoué : relance sur
    // GitHub avec le jeton du worker. Le cycle reste "en cours" : c'est le run
    // GitHub qui signalera /termine (garde-fou de 20 min sinon).
    if (url.pathname === '/secours') {
      if (request.method !== 'POST') return new Response('Method not allowed', { status: 405 });
      if (!SECOURS_GITHUB) {
        console.log('secours demandé par le téléphone → ignoré (secours GitHub suspendu)');
        return new Response(null, { status: 204 });
      }
      let corps = {};
      try { corps = await request.json(); } catch {}
      const ok = await lancer(env, 'auto_prepa.yml', {
        force: 'true', source: 'telephone-echec',
        trace: String((corps && corps.raison) || 'échec sur le téléphone').slice(0, 200),
      });
      console.log(`secours demandé par le téléphone → GitHub : ${ok ? 'ok' : 'échec'}`);
      return new Response(null, { status: ok ? 204 : 502 });
    }

    // Même secours pour la carte « Déplacer commandes » : le téléphone repasse
    // à GitHub les commandes qu'il n'a pas pu déplacer.
    if (url.pathname === '/secours-deplacement') {
      if (request.method !== 'POST') return new Response('Method not allowed', { status: 405 });
      let corps = {};
      try { corps = await request.json(); } catch {}
      if (!corps || !corps.inputs || !corps.inputs.numeros) return new Response('Bad request', { status: 400 });
      const ok = await lancer(env, 'deplacer_commandes.yml', corps.inputs);
      console.log(`déplacement repassé par le téléphone → GitHub : ${ok ? 'ok' : 'échec'}`);
      return new Response(null, { status: ok ? 204 : 502 });
    }

    // Même secours pour la carte « Contrôle Stocks » : contrôle échoué ou
    // interrompu sur le téléphone.
    if (url.pathname === '/secours-controle') {
      if (request.method !== 'POST') return new Response('Method not allowed', { status: 405 });
      let corps = {};
      try { corps = await request.json(); } catch {}
      if (!corps || !corps.inputs || !corps.inputs.jours) return new Response('Bad request', { status: 400 });
      const ok = await lancer(env, 'controle_stocks.yml', corps.inputs);
      console.log(`contrôle de stock repassé par le téléphone → GitHub : ${ok ? 'ok' : 'échec'}`);
      return new Response(null, { status: ok ? 204 : 502 });
    }

    // Tâche proposée au téléphone par son workflow GitHub.
    const tache = url.pathname.match(/^\/(tache|secours-tache)\/(\w+)$/);
    if (tache && TACHES.has(tache[2])) {
      if (request.method !== 'POST') return new Response('Method not allowed', { status: 405 });
      const [, route, nom] = tache;
      let corps = null;
      try { corps = await request.json(); } catch {}
      if (!corps || typeof corps.inputs !== 'object') return new Response('Bad request', { status: 400 });
      if (route === 'tache') {
        // Sans paramètre : peut-être l'ancien cronjob, en double du planning.
        const inputs = Object.values(corps.inputs || {});
        if (PLANNING.some((t) => t.nom === nom) && !inputs.some((v) => v && v !== 'false')
            && !(await prendre(env, nom, String(corps.id || '')))) {
          console.log(`${nom} : déjà lancé par le planning, demande ignorée`);
          return Response.json({ etat: 'accepte' });
        }
        const inputsTache = { ...corps.inputs };
        delete inputsTache.secours;
        const id = String(corps.id || '');
        let etat = await confierTache(env, nom, inputsTache, id);
        // Muet : 'github' (le workflow continue) ou 'reporte' (il s'arrête).
        if (etat === 'absent' || (etat === 'incertain' && delais(nom).github)) {
          etat = (await signalerMuet(env, { nom, chemin: `/tache/${nom}`, inputs: inputsTache, id })).action;
        }
        console.log(`${nom} proposé au téléphone : ${etat}`);
        return Response.json({ etat });
      }
      // Tâche échouée ou interrompue sur le téléphone. secours = true : le
      // workflow l'exécute sans la proposer de nouveau au téléphone.
      const ok = await lancer(env, `${nom}.yml`, { ...corps.inputs, secours: 'true' });
      console.log(`${nom} repassé par le téléphone → GitHub : ${ok ? 'ok' : 'échec'}`);
      return new Response(null, { status: ok ? 204 : 502 });
    }

    // Battement du téléphone (une fois par minute) : prouve qu'il est en service.
    if (url.pathname === '/battement') {
      if (request.method !== 'POST') return new Response('Method not allowed', { status: 405 });
      await debounce(env).fetch('https://debounce/battement', {
        method: 'POST', body: await request.text(),   // { batterie } : relevés à garder
      });
      return new Response(null, { status: 204 });
    }

    // Consommation R2 du compte pour alerte_r2.py sur le téléphone : requête
    // figée, le jeton Cloudflare ne sort jamais du worker.
    if (url.pathname === '/consommation-r2') {
      if (request.method !== 'POST') return new Response('Method not allowed', { status: 405 });
      let corps = null;
      try { corps = await request.json(); } catch {}
      const instant = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/;
      if (!corps || !instant.test(corps.debut) || !instant.test(corps.fin)) {
        return new Response('Bad request', { status: 400 });
      }
      if (!env.CLOUDFLARE_API_TOKEN || !env.CLOUDFLARE_ACCOUNT_ID) {
        return new Response('Not configured', { status: 503 });
      }
      const reponse = await fetch('https://api.cloudflare.com/client/v4/graphql', {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${env.CLOUDFLARE_API_TOKEN}`,
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({
          query: REQUETE_R2,
          variables: { compte: env.CLOUDFLARE_ACCOUNT_ID, debut: corps.debut, fin: corps.fin },
        }),
      });
      console.log(`consommation R2 : HTTP ${reponse.status}`);
      return new Response(reponse.body, {
        status: reponse.ok ? 200 : 502, headers: { 'Content-Type': 'application/json' },
      });
    }

    // Visuels produits manquants, envoyés par le téléphone (visuels_coursesu.py) :
    // HEAD = déjà dans le bucket ? PUT = ajout, sans jamais remplacer l'existant.
    const visuel = url.pathname.match(/^\/visuel\/(\d{8,14}\.png)$/);
    if (visuel) {
      const cle = visuel[1];
      if (request.method !== 'HEAD' && request.method !== 'PUT') {
        return new Response('Method not allowed', { status: 405 });
      }
      const present = await env.VISUELS.head(cle);
      if (request.method === 'HEAD') return new Response(null, { status: present ? 200 : 404 });
      if (present) return new Response(null, { status: 204 });
      if (Number(request.headers.get('content-length') || 0) > TAILLE_MAX_VISUEL) {
        return new Response('Too large', { status: 413 });
      }
      const image = await request.arrayBuffer();
      const signature = [...new Uint8Array(image.slice(0, 4))].join();
      if (image.byteLength > TAILLE_MAX_VISUEL || signature !== '137,80,78,71') {
        return new Response('Bad request', { status: 400 });
      }
      await env.VISUELS.put(cle, image, { httpMetadata: { contentType: 'image/png' } });
      console.log(`visuel ajouté : ${cle}`);
      return new Response(null, { status: 201 });
    }

    // Produits du plus au moins commandé (collecte_ean.py) : ceux sans visuel
    // sont gardés pour la carte « Visuels manquants » du worker wf. Une clé
    // avec « / » n'est jamais servie par le worker public « visuels ».
    if (url.pathname === '/liste-visuels') {
      if (request.method !== 'PUT') return new Response('Method not allowed', { status: 405 });
      let produits = null;
      try { produits = await request.json(); } catch {}
      if (!Array.isArray(produits) || !produits.length
          || !produits.every((p) => Array.isArray(p) && /^\d{13}$/.test(p[0]) && typeof p[1] === 'string')) {
        return new Response('Bad request', { status: 400 });
      }
      const presents = new Set();
      let page = {};
      do {
        page = await env.VISUELS.list({ cursor: page.cursor });
        for (const objet of page.objects) presents.add(objet.key);
      } while (page.truncated);
      const manquants = produits.filter(([ean]) => !presents.has(`${ean}.png`)
        && !presents.has(`introuvables/${ean}`));
      await env.VISUELS.put('config/visuels_manquants.json', JSON.stringify(manquants),
        { httpMetadata: { contentType: 'application/json' } });
      console.log(`visuels manquants : ${manquants.length} sur ${produits.length}`);
      return Response.json({ manquants: manquants.length });
    }

    return new Response('Not found', { status: 404 });
  },

  async scheduled(event, env, ctx) {
    if (CRONS_PLANNING.includes(event.cron)) {
      const instant = heurePrevue(event.cron, event.scheduledTime);
      await Promise.all(tachesPrevues(instant).map((nom) => lancerPlanifiee(env, nom, instant)));
    } else if (event.cron === '17 3 * * *') {
      ctx.waitUntil(lancer(env, 'gmail_watch.yml', {}));
    } else {
      // force=true : la fenêtre horaire du workflow suppose un démarrage à la
      // minute près (minute % 5, minute < 3) ; un run du filet démarré avec une
      // minute de retard serait sauté. Un run sans rien à traiter s'arrête de
      // toute façon en quelques secondes.
      ctx.waitUntil(lancer(env, 'auto_prepa.yml', { force: 'true', source: 'filet' }));
    }
  },
};
