// Relais de notification vers l'appli de préparation (Firebase Cloud
// Messaging, message « data » prioritaire).
//
//   POST /register-token  {token}           l'appli enregistre son token FCM
//   POST /notify          {numero[, bon]}   aut_prep signale un nouveau bon
//   POST /notify-stock    (corps ignoré)    aut_prep signale stock.xlsx/vms.xlsx a jour
//
// `bon` (facultatif) : bon_prepa_NUMERO.txt compressé (zlib, niveau 9) puis
// encodé en base64 par aut_prep. Transmis dans le champ « bon » du message
// s'il tient dans la limite FCM (4 Ko de données), sinon découpé en
// PARTIES_MAX messages au plus (champs partie, parties, envoi) : l'appli
// l'affiche alors sans attendre Drive. Au-delà, le message part sans lui et
// l'appli télécharge le bon sur Drive, comme avant.
//
// /notify-stock ne joint jamais de fichier (stock.xlsx et vms.xlsx sont bien
// trop volumineux pour un message FCM) : juste le signal « va les
// retélécharger dans MobUDrive_Bons », pour que l'appli le fasse seule, sans
// attendre que l'utilisateur ouvre les paramètres pour forcer la mise à jour.
//
// Toutes les routes exigent « Authorization: Bearer RELAY_SECRET ».

const KV_TOKEN_KEY = "device_token";
const FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging";
// Limite FCM : 4096 octets pour l'ensemble des clés et valeurs de « data ».
const BON_MAX = 3600;
// Nombre maximal de messages pour un même bon.
const PARTIES_MAX = 4;

function unauthorized() {
  return new Response("Unauthorized", { status: 401 });
}

function checkSecret(request, env) {
  const auth = request.headers.get("Authorization") || "";
  const provided = auth.startsWith("Bearer ") ? auth.slice(7) : "";
  return provided.length > 0 && provided === env.RELAY_SECRET;
}

function base64UrlFromBytes(bytes) {
  let binary = "";
  for (const b of bytes) binary += String.fromCharCode(b);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function base64UrlFromString(str) {
  return base64UrlFromBytes(new TextEncoder().encode(str));
}

function pemToDer(pem) {
  const body = pem
    .replace(/-----BEGIN PRIVATE KEY-----/, "")
    .replace(/-----END PRIVATE KEY-----/, "")
    .replace(/\s+/g, "");
  const binary = atob(body);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  return bytes.buffer;
}

async function signServiceAccountJwt(serviceAccount) {
  const now = Math.floor(Date.now() / 1000);
  const header = { alg: "RS256", typ: "JWT" };
  const claims = {
    iss: serviceAccount.client_email,
    scope: FCM_SCOPE,
    aud: "https://oauth2.googleapis.com/token",
    iat: now,
    exp: now + 3600,
  };
  const unsigned = `${base64UrlFromString(JSON.stringify(header))}.${base64UrlFromString(JSON.stringify(claims))}`;
  const key = await crypto.subtle.importKey(
    "pkcs8",
    pemToDer(serviceAccount.private_key),
    { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const signature = await crypto.subtle.sign(
    "RSASSA-PKCS1-v1_5",
    key,
    new TextEncoder().encode(unsigned),
  );
  return `${unsigned}.${base64UrlFromBytes(new Uint8Array(signature))}`;
}

// Jeton OAuth Google gardé en mémoire de l'isolat (valable 1 h) : évite une
// signature et un aller-retour vers Google à chaque notification.
let jetonCache = { valeur: null, expire: 0 };

async function getGoogleAccessToken(serviceAccount) {
  if (jetonCache.valeur && Date.now() < jetonCache.expire) return jetonCache.valeur;
  const assertion = await signServiceAccountJwt(serviceAccount);
  const res = await fetch("https://oauth2.googleapis.com/token", {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      grant_type: "urn:ietf:params:oauth:grant-type:jwt-bearer",
      assertion,
    }),
  });
  if (!res.ok) {
    throw new Error(`OAuth token Google refusé (HTTP ${res.status}) : ${await res.text()}`);
  }
  const { access_token, expires_in } = await res.json();
  jetonCache = { valeur: access_token, expire: Date.now() + ((expires_in || 3600) - 300) * 1000 };
  return access_token;
}

async function sendFcmData(serviceAccount, deviceToken, data) {
  const accessToken = await getGoogleAccessToken(serviceAccount);
  const res = await fetch(
    `https://fcm.googleapis.com/v1/projects/${serviceAccount.project_id}/messages:send`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${accessToken}`,
        "content-type": "application/json",
      },
      body: JSON.stringify({
        message: {
          token: deviceToken,
          data,
          android: { priority: "high" },
        },
      }),
    },
  );
  const body = await res.text();
  if (!res.ok) {
    if (res.status === 401) jetonCache = { valeur: null, expire: 0 };
    throw new Error(`FCM send refusé (HTTP ${res.status}) : ${body}`);
  }
  return body;
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (request.method === "GET" && url.pathname === "/") {
      return new Response("push-relay OK", { status: 200 });
    }
    if (request.method !== "POST") {
      return new Response("Not found", { status: 404 });
    }
    if (!checkSecret(request, env)) return unauthorized();

    if (url.pathname === "/register-token") {
      let payload;
      try {
        payload = await request.json();
      } catch {
        return new Response("JSON invalide", { status: 400 });
      }
      const token = String(payload.token || "").trim();
      if (!token) return new Response("token manquant", { status: 400 });
      await env.PUSH_TOKENS.put(KV_TOKEN_KEY, token);
      return new Response("OK", { status: 200 });
    }

    if (url.pathname === "/notify") {
      let payload = {};
      try {
        payload = await request.json();
      } catch {
        // corps vide ou invalide : notification sans numéro
      }
      const deviceToken = await env.PUSH_TOKENS.get(KV_TOKEN_KEY);
      if (!deviceToken) {
        console.log("notify: aucun token enregistré, notification ignorée");
        return new Response("Aucun appareil enregistré", { status: 204 });
      }
      let serviceAccount;
      try {
        serviceAccount = JSON.parse(env.FIREBASE_SERVICE_ACCOUNT_JSON);
      } catch {
        return new Response("FIREBASE_SERVICE_ACCOUNT_JSON mal configuré", { status: 500 });
      }
      const base = { type: "nouvelle_commande", numero: String(payload.numero || "") };
      const bon = typeof payload.bon === "string" ? payload.bon : "";
      // Bon trop gros pour un message : découpé en morceaux de BON_MAX
      // caractères, envoyés en même temps (partie/parties/envoi pour que
      // l'appli les rassemble).
      const morceaux = [];
      if (bon && bon.length <= BON_MAX * PARTIES_MAX) {
        for (let i = 0; i < bon.length; i += BON_MAX) morceaux.push(bon.slice(i, i + BON_MAX));
      }
      let messages = [base];
      if (morceaux.length === 1) {
        messages = [{ ...base, bon: morceaux[0] }];
      } else if (morceaux.length > 1) {
        const envoi = String(Date.now());
        messages = morceaux.map((m, i) => ({
          ...base, bon: m, partie: String(i + 1), parties: String(morceaux.length), envoi,
        }));
      }
      try {
        await Promise.all(messages.map((d) => sendFcmData(serviceAccount, deviceToken, d)));
      } catch (err) {
        if (!morceaux.length) {
          console.log(`notify: échec envoi FCM : ${err.message}`);
          return new Response(`Echec envoi FCM : ${err.message}`, { status: 502 });
        }
        // Refus avec le bon : message sans bon, l'appli ira sur Drive.
        console.log(`notify: échec avec le bon, renvoi sans : ${err.message}`);
        morceaux.length = 0;
        try {
          await sendFcmData(serviceAccount, deviceToken, base);
        } catch (err2) {
          console.log(`notify: échec envoi FCM : ${err2.message}`);
          return new Response(`Echec envoi FCM : ${err2.message}`, { status: 502 });
        }
      }
      // « OK bon N » : aut_prep sait que l'appli a reçu le bon (en N messages)
      // et n'a pas à aller le chercher sur Drive.
      return new Response(morceaux.length ? `OK bon ${morceaux.length}` : "OK", { status: 200 });
    }

    if (url.pathname === "/notify-stock") {
      const deviceToken = await env.PUSH_TOKENS.get(KV_TOKEN_KEY);
      if (!deviceToken) {
        console.log("notify-stock: aucun token enregistré, notification ignorée");
        return new Response("Aucun appareil enregistré", { status: 204 });
      }
      let serviceAccount;
      try {
        serviceAccount = JSON.parse(env.FIREBASE_SERVICE_ACCOUNT_JSON);
      } catch {
        return new Response("FIREBASE_SERVICE_ACCOUNT_JSON mal configuré", { status: 500 });
      }
      try {
        await sendFcmData(serviceAccount, deviceToken, { type: "maj_stock" });
      } catch (err) {
        console.log(`notify-stock: échec envoi FCM : ${err.message}`);
        return new Response(`Echec envoi FCM : ${err.message}`, { status: 502 });
      }
      return new Response("OK", { status: 200 });
    }

    return new Response("Not found", { status: 404 });
  },
};
