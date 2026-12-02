#!/bin/zsh
# Construye Dictado.app — la app que se ve en Launchpad, Finder y Aplicaciones.
#
#   scripts/build_app.sh              # deja el bundle en bin/Dictado.app
#   scripts/build_app.sh --install    # además lo copia a /Applications
#
# Sobre los permisos: TCC los asocia al bundle firmado, no a la ruta. Al pasar
# de correr desde la terminal a correr como app, macOS los vuelve a pedir una
# vez (Micrófono, Accesibilidad, Monitorización de entrada) — es esperado.
set -e
cd "$(dirname "$0")/.."
ROOT="$PWD"
source "$ROOT/scripts/_env.sh"

APP="$ROOT/bin/Dictado.app"
CONTENTS="$APP/Contents"
VERSION=$("$ROOT/.venv/bin/python" -c "import dictado; print(dictado.__version__)" 2>/dev/null || echo 2.1.0)

if [[ ! -x "$ROOT/.venv/bin/python3.12" ]]; then
  echo "Falta $ROOT/.venv/bin/python3.12 — crea el venv antes de empaquetar." >&2
  exit 1
fi

echo "▸ Generando iconos…"
"$ROOT/.venv/bin/python" "$ROOT/scripts/make_icon.py" > /dev/null

echo "▸ Compilando el lanzador (Python empotrado)…"
rm -rf "$APP"
mkdir -p "$CONTENTS/MacOS" "$CONTENTS/Resources"

# El lanzador ENLAZA libpython en vez de ejecutar el binario del venv. Es la
# única forma de que el proceso sea Dictado: `bin/python3.12` de Homebrew
# re-ejecuta Python.app, y entonces macOS ve "Python" en el Dock y TCC le pide
# los permisos a Python, no a Dictado. Ver native/dictado-launcher.m.
PY_INC=$("$ROOT/.venv/bin/python" -c "import sysconfig;print(sysconfig.get_paths()['include'])")
PY_LIB=$("$ROOT/.venv/bin/python" -c "import sysconfig;print(sysconfig.get_config_var('LIBDIR'))")
if [[ ! -f "$PY_INC/Python.h" ]]; then
  echo "Faltan las cabeceras de Python en $PY_INC" >&2
  exit 1
fi
clang -O2 -fobjc-arc "$ROOT/native/dictado-launcher.m" \
  -o "$CONTENTS/MacOS/dictado" \
  -I"$PY_INC" -L"$PY_LIB" -lpython3.12 \
  -framework Cocoa

cp "$ROOT/assets/AppIcon.icns" "$CONTENTS/Resources/AppIcon.icns"

cat > "$CONTENTS/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleExecutable</key>
    <string>dictado</string>
    <key>CFBundleIdentifier</key>
    <string>$DICTADO_BUNDLE_ID</string>
    <key>CFBundleName</key>
    <string>Dictado</string>
    <key>CFBundleDisplayName</key>
    <string>Dictado</string>
    <key>CFBundleIconFile</key>
    <string>AppIcon</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>$VERSION</string>
    <key>CFBundleVersion</key>
    <string>$VERSION</string>
    <key>LSMinimumSystemVersion</key>
    <string>14.0</string>
    <!-- Utilidad de barra de menú: sin icono en el Dock ni en el conmutador de
         apps, igual que Wispr Flow o Typeless. Sigue apareciendo en Launchpad
         y en Aplicaciones. -->
    <key>LSUIElement</key>
    <true/>
    <key>NSMicrophoneUsageDescription</key>
    <string>Dictado graba tu voz en el Mac para transcribirla. El audio nunca sale del equipo.</string>
    <key>NSSpeechRecognitionUsageDescription</key>
    <string>Dictado transcribe la voz con modelos locales; no usa el reconocimiento de voz de Apple.</string>
    <!-- Ruta del proyecto (venv, modelos, config). La lee el lanzador. -->
    <key>DictadoProjectRoot</key>
    <string>$ROOT</string>
</dict>
</plist>
EOF

# Elegir identidad de firma. Importa MUCHO: con firma ad-hoc, el requisito
# designado sale del hash del binario, así que cada recompilación invalida en
# silencio los permisos de TCC ya concedidos (Micrófono, Accesibilidad,
# Monitorización de entrada) y la app deja de responder al hotkey sin decir
# nada. Con un certificado real, el requisito depende del certificado y los
# permisos sobreviven a recompilar.
#   Prioridad: $DICTADO_SIGN_IDENTITY > Apple Development > identidad propia > ad-hoc
# Un certificado de Apple va antes que uno autofirmado: es igual de estable y
# además evita que crear la identidad propia cambie la firma de una app cuyos
# permisos ya estaban concedidos.
if [[ -n "$DICTADO_SIGN_IDENTITY" ]]; then
  IDENTITY="$DICTADO_SIGN_IDENTITY"
elif security find-identity -v -p codesigning 2>/dev/null | grep -q "Apple Development"; then
  IDENTITY=$(security find-identity -v -p codesigning | grep -m1 "Apple Development" | sed 's/.*"\(.*\)".*/\1/')
elif security find-certificate -c "Dictado Self-Signed" >/dev/null 2>&1; then
  # OJO: `find-identity -p codesigning` NO lista un certificado autofirmado,
  # porque no está en la cadena de confianza del sistema. Pero codesign sí lo
  # usa. Por eso se busca el certificado, no la identidad.
  IDENTITY="Dictado Self-Signed"
else
  IDENTITY="-"
fi

if [[ "$IDENTITY" == "-" ]]; then
  echo "▸ Firmando (ad-hoc)…"
  echo "  OJO: sin certificado, cada recompilación invalida los permisos de macOS."
  echo "  Crea una identidad estable con: scripts/make_signing_cert.sh"
else
  echo "▸ Firmando con «$IDENTITY»…"
fi
codesign --force --deep --sign "$IDENTITY" "$APP"
codesign --verify --strict "$APP" && echo "  firma OK"

# Launchpad y Finder cachean iconos con saña.
touch "$APP"
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister \
  -f "$APP" 2>/dev/null || true

echo "✓ $APP"

if [[ "$1" == "--install" ]]; then
  pkill -f "dictado.main" 2>/dev/null || true
  rm -rf "/Applications/Dictado.app"
  cp -R "$APP" /Applications/
  touch "/Applications/Dictado.app"
  /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister \
    -f "/Applications/Dictado.app" 2>/dev/null || true
  echo "✓ /Applications/Dictado.app  —  ábrela desde Launchpad"
fi
