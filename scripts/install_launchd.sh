#!/bin/zsh
# Instala (o desinstala con --uninstall) el LaunchAgent de dictado.
# Tras instalar, la app arranca sola en cada login y se relanza si crashea.
set -e
cd "$(dirname "$0")/.."
source scripts/_env.sh

LABEL=$DICTADO_BUNDLE_ID
PLIST_DST=$HOME/Library/LaunchAgents/$LABEL.plist

if [[ "$1" == "--uninstall" ]]; then
  launchctl bootout gui/$UID/$LABEL 2>/dev/null || true
  rm -f "$PLIST_DST"
  echo "LaunchAgent desinstalado (la app deja de arrancar al login)."
  exit 0
fi

if [[ ! -d /Applications/Dictado.app ]]; then
  echo "Falta /Applications/Dictado.app — constrúyela primero:" >&2
  echo "  scripts/build_app.sh --install" >&2
  exit 1
fi

# Detener cualquier instancia manual antes de traspasar el control a launchd.
pkill -f dictado.main 2>/dev/null || true
sleep 1

mkdir -p "$HOME/Library/LaunchAgents"
sed "s/__LABEL__/$LABEL/g" launchd/dictado.plist.template > "$PLIST_DST"
launchctl bootout gui/$UID/$LABEL 2>/dev/null || true
launchctl bootstrap gui/$UID "$PLIST_DST"
echo "LaunchAgent instalado y lanzado. Log: ~/Library/Logs/Dictado.log"
echo
echo "Si es la primera vez, macOS pedirá los permisos. En Ajustes → Privacidad y seguridad:"
echo "  • Micrófono                 → activar Dictado"
echo "  • Accesibilidad             → activar Dictado   (pegar con Cmd+V)"
echo "  • Monitorización de entrada → activar Dictado   (atajo global)"
