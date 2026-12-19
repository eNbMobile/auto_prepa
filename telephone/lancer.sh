#!/data/data/com.termux/files/usr/bin/bash
# Lance le relais aut_prep et le tunnel Cloudflare, et les relance s'ils
# s'arrêtent. Copié dans ~/.termux/boot/ : démarre tout seul avec le téléphone.
termux-wake-lock
set -a; . ~/.auto_prepa.env; set +a
mkdir -p ~/.auto_prepa

# Une seule instance de chaque boucle.
pkill -f "auto_prepa/relais_telephone.py" 2>/dev/null
pkill -f "cloudflared tunnel" 2>/dev/null
pkill -f "boucle_auto_prepa" 2>/dev/null

nohup bash -c 'exec -a boucle_auto_prepa bash -c "while true; do python ~/auto_prepa/relais_telephone.py; sleep 5; done"' \
  >> ~/.auto_prepa/relais.log 2>&1 &

if [ -f ~/.cloudflared/config.yml ]; then
  nohup bash -c 'exec -a boucle_auto_prepa bash -c "while true; do cloudflared tunnel run; sleep 5; done"' \
    >> ~/.auto_prepa/tunnel.log 2>&1 &
fi
echo "Relais lancé (journal : ~/.auto_prepa/relais.log)"
