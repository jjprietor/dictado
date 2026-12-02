#!/bin/zsh
# Crea una identidad de firma propia y estable para Dictado.app.
#
# El problema que resuelve: con firma ad-hoc (`codesign -s -`), el requisito
# designado del bundle se deriva del hash del binario. Cada recompilación lo
# cambia, macOS lo considera "otra app", y TODOS los permisos concedidos
# (Micrófono, Accesibilidad, Monitorización de entrada) se invalidan en
# silencio: la app arranca bien y la tecla deja de responder.
#
# Con un certificado propio, el requisito designado pasa a depender del
# certificado, que no cambia. Se conceden los permisos UNA vez y sobreviven a
# todas las recompilaciones.
#
#   scripts/make_signing_cert.sh            # crea la identidad si no existe
#   scripts/make_signing_cert.sh --remove   # la borra
#
# No es un certificado de Apple Developer: no sirve para distribuir la app a
# otros Macs, solo para darle identidad estable en este.
set -e

CN="Dictado Self-Signed"
KEYCHAIN="$HOME/Library/Keychains/login.keychain-db"

if [[ "$1" == "--remove" ]]; then
  security delete-identity -c "$CN" "$KEYCHAIN" 2>/dev/null && echo "Identidad eliminada." \
    || echo "No había identidad que eliminar."
  exit 0
fi

# find-identity -p codesigning NO lista certificados autofirmados (no están en
# la cadena de confianza), aunque codesign sí los use. Se busca el certificado.
if security find-certificate -c "$CN" >/dev/null 2>&1; then
  echo "✓ La identidad «$CN» ya existe — nada que hacer."
  exit 0
fi

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

# extendedKeyUsage=codeSigning es lo que hace que codesign la acepte.
cat > "$TMP/openssl.cnf" <<'EOF'
[ req ]
distinguished_name = dn
x509_extensions    = ext
prompt             = no
[ dn ]
CN = Dictado Self-Signed
[ ext ]
basicConstraints       = critical,CA:false
keyUsage               = critical,digitalSignature
extendedKeyUsage       = critical,codeSigning
EOF

echo "▸ Generando certificado…"
openssl req -x509 -newkey rsa:2048 -nodes -days 3650 \
  -keyout "$TMP/key.pem" -out "$TMP/cert.pem" -config "$TMP/openssl.cnf" 2>/dev/null
# -legacy: OpenSSL 3 usa por defecto un MAC (SHA-256) que el `security` de
# macOS no verifica, y el import falla con "MAC verification failed".
openssl pkcs12 -export -legacy -inkey "$TMP/key.pem" -in "$TMP/cert.pem" \
  -out "$TMP/identity.p12" -passout pass:dictado -name "$CN" 2>/dev/null

echo "▸ Importando al llavero…"
# -T autoriza a codesign a usar la clave sin preguntar cada vez.
security import "$TMP/identity.p12" -k "$KEYCHAIN" -P dictado \
  -T /usr/bin/codesign -T /usr/bin/security >/dev/null

echo "▸ Autorizando a codesign a usar la clave…"
echo "  (macOS pedirá tu contraseña del llavero una vez)"
security set-key-partition-list -S apple-tool:,apple:,codesign: \
  -s -k "" "$KEYCHAIN" >/dev/null 2>&1 \
  || echo "  · No se pudo preautorizar; codesign preguntará 'Permitir' la primera vez."

# Verificación de verdad: intentar firmar algo. Es la única prueba fiable,
# porque find-identity no ve los certificados autofirmados.
PROBE=$(mktemp); cp /bin/echo "$PROBE"
if codesign --force --sign "$CN" "$PROBE" >/dev/null 2>&1; then
  rm -f "$PROBE"
  echo "✓ Identidad «$CN» lista y probada."
  echo "  Reconstruye con scripts/build_app.sh --install y concede los permisos UNA vez."
else
  rm -f "$PROBE"
  echo "✗ La identidad no quedó disponible para firmar." >&2
  exit 1
fi
