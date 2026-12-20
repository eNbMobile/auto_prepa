# Worker « notif » : push vers l'appli de préparation

Relais entre aut_prep et l'appli de préparation (Firebase Cloud Messaging,
message « data » prioritaire). Déployé par `deploy_tableau_de_bord.yml` à
chaque modification de ce dossier poussée sur main.

- `POST /register-token` `{token}` : l'appli enregistre son token FCM (un seul
  appareil, clé `device_token` du KV `PUSH_TOKENS`).
- `POST /notify` `{numero[, bon]}` : aut_prep signale un nouveau bon.
  Message envoyé : `{type: "nouvelle_commande", numero[, bon]}`.

Les deux routes exigent `Authorization: Bearer RELAY_SECRET`.

## Bon joint au message

`bon` : `bon_prepa_NUMERO.txt` compressé avec zlib (niveau 9) puis encodé en
base64 standard. Il n'est joint que s'il fait au plus 3 600 caractères (la
limite FCM est de 4 Ko pour toutes les données du message) ; la réponse vaut
alors `OK bon`, sinon `OK`.

Côté aut_prep, la variable `PUSH_BON=1` (dans `~/.auto_prepa.env` sur le
téléphone) envoie le push avec le bon **avant** le dépôt sur Drive. À
n'activer qu'une fois l'appli capable de lire le champ `bon` : sans lui, elle
chercherait sur Drive un bon pas encore déposé. Un bon trop gros pour le
message part comme avant (push après le dépôt Drive).

Côté appli : si `bon` est présent, `Base64.decode` puis `Inflater` (zlib)
donnent exactement le contenu de `bon_prepa_NUMERO.txt` ; l'enregistrer sous ce
nom là où l'appli range les bons téléchargés, puis l'afficher. Sinon,
téléchargement depuis Drive comme avant.
