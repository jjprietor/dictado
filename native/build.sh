#!/bin/zsh
# Compila dictado-tap y lo empaqueta como app bundle mínima (bin/DictadoTap.app).
# El bundle es necesario para que macOS muestre el prompt TCC de "Grabación de
# audio del sistema" y liste la app en Privacidad y seguridad — un binario
# suelto con firma adhoc no consigue ninguna de las dos cosas.
set -e
cd "$(dirname "$0")"
source ../scripts/_env.sh

APP=../bin/DictadoTap.app
mkdir -p "$APP/Contents/MacOS"

swiftc -O dictado-tap.swift -o "$APP/Contents/MacOS/dictado-tap" \
  -framework CoreAudio -framework AVFoundation

cat > "$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleExecutable</key>
    <string>dictado-tap</string>
    <key>CFBundleIdentifier</key>
    <string>${DICTADO_BUNDLE_ID}-tap</string>
    <key>CFBundleName</key>
    <string>DictadoTap</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>1.0</string>
    <key>LSUIElement</key>
    <true/>
    <key>NSAudioCaptureUsageDescription</key>
    <string>dictado necesita capturar el audio del sistema para transcribir las voces de los demás participantes de la reunión.</string>
</dict>
</plist>
EOF

codesign --force --deep --sign - "$APP"
echo "OK: $APP"
