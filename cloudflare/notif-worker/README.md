# Worker « notif » : push vers l'appli de préparation

Relais entre aut_prep et l'appli de préparation (Firebase Cloud Messaging,
message « data » prioritaire). Déployé par `deploy_tableau_de_bord.yml` à
chaque modification de ce dossier poussée sur main.

- `POST /register-token` `{token}` : l'appli enregistre son token FCM (un seul
  appareil, clé `device_token` du KV `PUSH_TOKENS`).
- `POST /notify` `{numero[, bon]}` : aut_prep signale un nouveau bon.
  Message envoyé : `{type: "nouvelle_commande", numero[, bon]}`.
- `POST /notify-stock` (corps ignoré) : aut_prep signale que stock.xlsx et/ou
  vms.xlsx viennent d'être déposés dans MobUDrive_Bons.
  Message envoyé : `{type: "maj_stock"}`, jamais de fichier joint (bien trop
  volumineux pour un message FCM) : l'appli retélécharge elle-même stock.xlsx
  et vms.xlsx depuis MobUDrive_Bons dès réception, sans attendre que
  l'utilisateur force la mise à jour depuis les paramètres.

Toutes les routes exigent `Authorization: Bearer RELAY_SECRET`.

## Bon joint au message

`bon` : `bon_prepa_NUMERO.txt` compressé avec zlib (niveau 9) puis encodé en
base64 standard. La limite FCM est de 4 Ko pour toutes les données d'un
message :

- jusqu'à 3 600 caractères, le bon part dans un seul message
  `{type, numero, bon}` ; réponse `OK bon` ;
- au-delà (jusqu'à 4 × 3 600), le worker le découpe en morceaux de 3 600
  caractères envoyés en même temps, chacun
  `{type, numero, bon: <morceau>, partie: "1".."N", parties: "N", envoi}`
  (`envoi` est le même pour tous les morceaux d'un envoi) ; réponse
  `OK bon N` ;
- trop gros, ou refusé par FCM : message `{type, numero}` sans bon ; réponse
  `OK`. L'appli télécharge alors le bon sur Drive.

Côté aut_prep (`~/.auto_prepa.env` sur le téléphone) :

- `PUSH_BON=1` : le push avec le bon part **avant** le dépôt sur Drive ;
- `PUSH_BON_PARTIES=N` (1 par défaut, 4 au plus) : nombre maximal de
  messages par bon. À relever seulement une fois l'appli capable de
  rassembler les morceaux.

Un bon qui ne tient pas part comme avant (push après le dépôt Drive).

Côté appli :

- un message avec `bon` sans `parties` : `Base64.decode` puis `Inflater`
  (zlib) donnent exactement `bon_prepa_NUMERO.txt` ;
- avec `parties` : garder les morceaux par `numero` + `envoi`, et une fois les
  `parties` reçus (dans n'importe quel ordre), les concaténer par `partie`
  croissante, puis décoder comme ci-dessus. S'il manque un morceau au bout
  de 2 s, télécharger le bon sur Drive ;
- dans tous les cas, l'enregistrer là où l'appli range les bons téléchargés,
  puis l'afficher. Sans `bon` : téléchargement depuis Drive comme avant.
