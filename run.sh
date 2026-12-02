#!/bin/zsh
# Lanza la app de menú desconectada de la terminal (sobrevive al cerrarla).
# Los permisos TCC se heredan de la app de terminal que ejecuta este script.
cd "$(dirname "$0")"
if pgrep -f "dictado.main" > /dev/null; then
  echo "dictado ya está corriendo (pkill -f dictado.main para detenerlo)"
  exit 0
fi
# Modelos ya en caché → sin llamadas al Hub (más rápido, sin warning de token).
export HF_HUB_OFFLINE=1
nohup .venv/bin/python -m dictado.main > /dev/null 2>&1 &
disown
echo "dictado corriendo en la barra de menú (log: ~/Library/Logs/Dictado.log)"
