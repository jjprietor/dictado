"""Fase 3: validar inyección de texto + restauración del portapapeles.

Uso:
  .venv/bin/python scripts/dev/phase3_inject.py
  .venv/bin/python scripts/dev/phase3_inject.py --text "hola desde dictado"

Da 3 segundos para enfocar la app destino (Notes, Slack, VS Code, terminal),
pega el texto, y verifica que el portapapeles original se restaure.

Requiere permiso de Accesibilidad (Ajustes → Privacidad → Accesibilidad).
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from AppKit import NSPasteboard

from dictado.config import load_config
from dictado.inject import paste_text


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--text", default="Hola, esto fue dictado localmente. Kubernetes, PostgreSQL, OAuth ✓")
    args = ap.parse_args()

    cfg = load_config()
    pb = NSPasteboard.generalPasteboard()

    marker = "CONTENIDO-ORIGINAL-DEL-USUARIO"
    pb.clearContents()
    pb.setString_forType_(marker, "public.utf8-plain-text")
    print(f"Portapapeles preparado con marcador: {marker!r}")

    print("Tienes 3 segundos para enfocar la app destino...")
    for i in (3, 2, 1):
        print(f"  {i}...")
        time.sleep(1)

    t0 = time.perf_counter()
    paste_text(args.text, cfg.inject)
    print(f"Pegado disparado en {(time.perf_counter() - t0) * 1000:.0f} ms")

    time.sleep(cfg.inject.restore_delay_s + 0.3)
    current = pb.stringForType_("public.utf8-plain-text")
    if current == marker:
        print("✓ Portapapeles restaurado correctamente")
    else:
        print(f"✗ Portapapeles NO restaurado. Contiene: {current!r}")


if __name__ == "__main__":
    main()
