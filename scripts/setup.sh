#!/bin/zsh
# Instala dictado en un Mac desde cero.
#
#   scripts/setup.sh
#
# Por qué hace falta esto y no basta con pasar el .app: el bundle pesa 460 KB
# y es solo un lanzador. El peso real vive fuera — venv con MLX (1.5 GB),
# modelos de Whisper y Silero (~2 GB), y el modelo de Ollama si se quiere la
# limpieza. Además el binario enlaza rutas absolutas del Mac donde se compiló.
# Así que compartir = compartir el repo y compilar aquí.
#
# Requisitos: Mac con Apple Silicon (MLX no corre en Intel), macOS 14+,
# Homebrew y las Command Line Tools de Xcode.
set -e
cd "$(dirname "$0")/.."
ROOT=$PWD

ok()   { print -P "  %F{green}✓%f $1"; }
warn() { print -P "  %F{yellow}!%f $1"; }
step() { print -P "\n%F{cyan}▸%f %B$1%b"; }
fail() { print -P "  %F{red}✗%f $1" >&2; exit 1; }

# ─────────────────────────── 1. Requisitos ───────────────────────────
step "Comprobando requisitos"

[[ "$(uname -m)" == "arm64" ]] || fail "dictado necesita Apple Silicon: MLX no tiene backend para Intel."
ok "Apple Silicon ($(sysctl -n machdep.cpu.brand_string))"

OS_MAJOR=$(sw_vers -productVersion | cut -d. -f1)
(( OS_MAJOR >= 14 )) || fail "Se necesita macOS 14 o posterior (tienes $(sw_vers -productVersion))."
ok "macOS $(sw_vers -productVersion)"

command -v brew >/dev/null || fail "Falta Homebrew. Instálalo desde https://brew.sh y repite."
ok "Homebrew"

xcode-select -p >/dev/null 2>&1 || fail "Faltan las Command Line Tools. Ejecuta: xcode-select --install"
command -v clang >/dev/null || fail "Falta clang (Command Line Tools incompletas)."
command -v swiftc >/dev/null || warn "Falta swiftc: el helper de audio del sistema no se podrá compilar (las reuniones online no capturarán al otro lado)."
ok "Herramientas de compilación"

DISK_GB=$(df -g "$ROOT" | awk 'NR==2{print $4}')
(( DISK_GB >= 12 )) || warn "Quedan ${DISK_GB} GB libres; el venv y los modelos ocupan ~8 GB."

# ────────────────────────── 2. Python 3.12 ──────────────────────────
step "Python 3.12"
# 3.12 y no más nuevo: MLX y varias dependencias aún no publican wheels para 3.14.
if ! brew list python@3.12 >/dev/null 2>&1; then
  echo "  Instalando python@3.12 con Homebrew…"
  brew install python@3.12
fi
PY312="$(brew --prefix python@3.12)/bin/python3.12"
[[ -x "$PY312" ]] || fail "No encuentro python3.12 en $PY312"
ok "$($PY312 -V)"

# ──────────────────── 3. Entorno virtual y paquetes ────────────────────
step "Entorno virtual y dependencias (tarda unos minutos)"
if [[ ! -x "$ROOT/.venv/bin/python3.12" ]]; then
  "$PY312" -m venv "$ROOT/.venv"
  ok "venv creado"
else
  ok "venv ya existe"
fi
"$ROOT/.venv/bin/pip" install --quiet --upgrade pip
"$ROOT/.venv/bin/pip" install --quiet -r "$ROOT/requirements.txt"
ok "dependencias instaladas"

# ───────────────────────── 4. Modelos ─────────────────────────
step "Descargando modelos (~2 GB, solo la primera vez)"
"$ROOT/.venv/bin/python" - <<'PY'
import sys, warnings
warnings.filterwarnings("ignore")

import numpy as np
silent = np.zeros(16000, dtype=np.float32)

# Whisper: la descarga ocurre en la primera transcripción, no al importar.
import mlx_whisper
from dictado.config import load_config
model = load_config().stt.models["whisper"]
print(f"  Whisper: {model}")
mlx_whisper.transcribe(silent, path_or_hf_repo=model, language="es",
                       task="transcribe", verbose=None)

from silero_vad import load_silero_vad
load_silero_vad()
print("  Silero VAD: listo")
PY
ok "modelos en caché"

# ──────────────── 5. Helper de audio del sistema (reuniones) ────────────────
step "Helper de audio del sistema"
if command -v swiftc >/dev/null; then
  "$ROOT/native/build.sh" >/dev/null && ok "DictadoTap.app compilado"
else
  warn "omitido (sin swiftc)"
fi

# ──────────────── 6. Identidad de firma y app ────────────────
step "Identidad de firma"
# Sin certificado, cada recompilación invalida los permisos ya concedidos.
if security find-identity -v -p codesigning 2>/dev/null | grep -q "Apple Development"; then
  ok "se usará tu certificado de Apple Development"
elif security find-certificate -c "Dictado Self-Signed" >/dev/null 2>&1; then
  ok "identidad propia «Dictado Self-Signed» ya creada"
else
  echo "  Creando una identidad propia para que los permisos de macOS no se"
  echo "  pierdan en cada recompilación…"
  "$ROOT/scripts/make_signing_cert.sh" || warn "no se pudo crear; se firmará ad-hoc"
fi

step "Construyendo Dictado.app"
"$ROOT/scripts/build_app.sh" --install

# ──────────────── 7. Pulido con IA (opcional) ────────────────
step "Pulido con IA (opcional)"
# El modelo se elige por RAM: Whisper ya ocupa ~2 GB y el sistema y tus apps
# necesitan el resto. Tabla completa y alternativas en docs/MODELOS.md.
RAM_GB=$(( $(sysctl -n hw.memsize) / 1073741824 ))
if   (( RAM_GB < 12 )); then REC="";                  REC_SIZE=""
elif (( RAM_GB < 20 )); then REC="qwen3:4b-instruct"; REC_SIZE="2.5 GB"
elif (( RAM_GB < 30 )); then REC="qwen3:8b";          REC_SIZE="5.2 GB"
elif (( RAM_GB < 44 )); then REC="qwen3:14b";         REC_SIZE="9.3 GB"
else                         REC="qwen3.6:35b-a3b";   REC_SIZE="23 GB"
fi
ok "RAM: ${RAM_GB} GB"

set_model() { "$ROOT/.venv/bin/python" -c "from dictado.config import save_state; save_state($1)"; }

if [[ -z "$REC" ]]; then
  warn "Con ${RAM_GB} GB es mejor dictar sin pulido: Whisper solo ya usa ~2 GB."
  echo "     Se deja desactivado. Si quieres probar: ollama pull qwen3:1.7b"
  set_model "cleanup_enabled=False"
elif ! command -v ollama >/dev/null; then
  warn "Ollama no está instalado: el dictado funcionará sin pulir el texto."
  echo "     Para activarlo:  brew install ollama && brew services start ollama"
  echo "                      ollama pull $REC      (recomendado para ${RAM_GB} GB, $REC_SIZE)"
  echo "     Luego elígelo en el menú Pulido con IA → Modelo."
  set_model "cleanup_model='$REC'"
elif ollama list 2>/dev/null | awk 'NR>1{print $1}' | grep -qx "$REC"; then
  ok "Ollama ya tiene $REC (recomendado para ${RAM_GB} GB)"
  set_model "cleanup_model='$REC'"
else
  echo "  Recomendado para ${RAM_GB} GB: $REC ($REC_SIZE)."
  read -q "?  ¿Descargarlo ahora con Ollama? [s/N] " && { echo; ollama pull "$REC" && ok "$REC listo"; } || echo
  set_model "cleanup_model='$REC'"
fi

# Vocabulario propio a partir del ejemplo (no se versiona).
[[ -f "$ROOT/vocabulary.json" ]] || cp "$ROOT/vocabulary.example.json" "$ROOT/vocabulary.json"

# ──────────────── 8. Qué falta por hacer a mano ────────────────
print -P "\n%F{green}%BInstalación terminada.%b%f"
cat <<'EOF'

Queda un paso que solo puedes dar tú, porque macOS no deja automatizarlo:
conceder los permisos. Abre Dictado desde Launchpad y acepta los diálogos, o
ve a Ajustes → Privacidad y seguridad y activa "Dictado" en:

  • Monitorización de entrada   → para oír la tecla del dictado
  • Accesibilidad               → para pegar el texto con Cmd+V
  • Micrófono                   → se pide en la primera grabación

El menú "Permisos" de la propia app dice cuáles faltan y abre el panel correcto.

Uso: mantén pulsada la tecla Option derecha (⌥), habla y suéltala.
Arranque automático al iniciar sesión:  scripts/install_launchd.sh
Registro:                              ~/Library/Logs/Dictado.log
EOF
