#!/data/data/com.termux/files/usr/bin/bash
# Installation du relais aut_prep sur le téléphone (Termux, depuis F-Droid).
# À lancer une fois (télécharger PUIS exécuter : avec « curl | bash », pkg
# lit l'entrée standard et avale la suite du script) :
#   read -rs GH_PAT && export GH_PAT   # coller le jeton GitHub, puis Entrée
#   curl -fsSLO -H "Authorization: Bearer $GH_PAT" https://raw.githubusercontent.com/eNbMobile/auto_prepa/main/telephone/installer.sh && bash installer.sh
# Relançable sans risque (met à jour ce qui est déjà installé).
set -e

echo "1/5 Paquets Termux"
# </dev/null : aucune question de pkg ne doit lire la suite du script.
# python-pillow et python-cryptography : paquets Termux précompilés (pip
# devrait sinon les compiler, cryptography exigeant Rust, indisponible ici).
# upgrade et pas seulement update : un paquet récent (poppler) installé sur
# des bibliothèques anciennes (libc++) ne démarre pas (« CANNOT LINK EXECUTABLE »).
pkg upgrade -y </dev/null
pkg install -y python git poppler cloudflared termux-api python-pillow python-cryptography \
  clang make libjpeg-turbo freetype </dev/null

echo "2/5 Code du dépôt"
# Jeton donné à git seulement si GitHub le demande (dépôt privé). Même texte
# dans relais_telephone.py (AUTH_GIT).
AUTH_GIT='!f() { [ "$1" = get ] || return 0; [ -n "$GH_PAT" ] || . ~/.auto_prepa.env; echo username=x-access-token; echo "password=$GH_PAT"; }; f'
if [ -d ~/auto_prepa/.git ]; then
  git -C ~/auto_prepa config credential.https://github.com.helper "$AUTH_GIT"
  git -C ~/auto_prepa pull --ff-only
else
  # -c : réglage gardé dans le dépôt cloné, pour les git pull suivants.
  git clone -c credential.https://github.com.helper="$AUTH_GIT" \
    https://github.com/eNbMobile/auto_prepa.git ~/auto_prepa
fi

echo "3/5 Dépendances Python"
# tzdata : Android ne fournit pas la base des fuseaux horaires (Europe/Paris).
pip install -r ~/auto_prepa/requirements.txt tzdata

echo "4/5 Fichier de configuration"
if [ ! -f ~/.auto_prepa.env ]; then
  cat > ~/.auto_prepa.env <<'CONF'
# Valeurs identiques aux secrets GitHub du même nom (TELEPHONE_TOKEN : nouveau
# jeton aléatoire, à mettre aussi dans le secret GitHub TELEPHONE_TOKEN).
# Entre apostrophes simples, sur une seule ligne.
GOOGLE_TOKEN_JSON=''
DRIVE_CONFIG_FOLDER_ID=''
GH_PAT=''
GMAIL_PUSH_TOKEN=''
TELEPHONE_TOKEN=''
# Jeton du tunnel (Zero Trust → Réseaux → Tunnels → auto-prepa → jeton)
TUNNEL_TOKEN=''
CONF
  chmod 600 ~/.auto_prepa.env
  echo "   → à remplir : nano ~/.auto_prepa.env"
else
  echo "   → déjà présent, inchangé"
fi

echo "5/5 Démarrage automatique (application Termux:Boot, depuis F-Droid)"
mkdir -p ~/.termux/boot
cp ~/auto_prepa/telephone/lancer.sh ~/.termux/boot/auto_prepa.sh
chmod +x ~/.termux/boot/auto_prepa.sh

echo
echo "Terminé. Reste : remplir ~/.auto_prepa.env (voir telephone/README.md),"
echo "puis : ~/.termux/boot/auto_prepa.sh"
