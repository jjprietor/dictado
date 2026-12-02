# Configuración compartida por los scripts de build e instalación.
#   source "$(dirname "$0")/_env.sh"     (desde scripts/ o native/)
#
# DICTADO_BUNDLE_ID es la identidad de la app ante macOS. Los permisos
# (Micrófono, Accesibilidad, Monitorización de entrada) se conceden a ESTE
# identificador: si lo cambias después de concederlos, macOS los vuelve a pedir.
# Para usar el tuyo, créalo en local.env (no se versiona):
#   echo 'DICTADO_BUNDLE_ID=com.tunombre.dictado' > local.env
DICTADO_ROOT="${0:A:h:h}"
[[ -f "$DICTADO_ROOT/local.env" ]] && source "$DICTADO_ROOT/local.env"
: ${DICTADO_BUNDLE_ID:=io.github.jjprietor.dictado}
