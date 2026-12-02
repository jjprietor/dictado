# Changelog

## 2.1.0 — 2026-12-01

Primera versión pública.

### Interfaz
- Píldora rediseñada: punto rojo que late y cronómetro al grabar, onda con
  envolvente y suavizado, brillo animado mientras procesa, ✓ al pegar y aviso
  cuando no se escuchó voz. Cambia de ancho y entra y sale con fundido.
  Aparece en la pantalla donde está el puntero.
- Icono de la barra de menú dibujado en vivo: rojo y animado con tu voz
  mientras grabas, ola mientras procesa, tachado en pausa.
- Menú reorganizado con SF Symbols y subtítulos: estado actual en la primera
  línea, **Copiar último dictado**, **Pulido con IA** con selector de modelo
  (lista los modelos instalados en Ollama) y **Ver registro…**.

### Estabilidad
- Arreglado un cierre intermitente (SIGTRAP) en macOS 26 al recrear el
  listener del teclado: pynput leía la distribución del teclado fuera del hilo
  principal.
- El event tap se reactiva solo si macOS lo desactiva por timeout.
- El micrófono se arranca fuera del callback del teclado.
- En modo "pulsar para empezar y parar", el estado ya no se desfasa si se pulsa
  mientras la app carga o está en pausa.
- Registro en `~/Library/Logs/Dictado.log`, con la traza de Python incluso en
  cierres nativos.
- Los mensajes del menú ya no se escriben desde hilos secundarios.

### Proyecto
- `config.local.yaml`, `state.yaml`, `vocabulary.json` y `local.env` separan
  tus ajustes del repo.
- `setup.sh` detecta tu RAM y recomienda (y ofrece descargar) el modelo de
  pulido. Guía en `docs/MODELOS.md`.
- Al cambiar de modelo desde el menú se descarga el anterior de la RAM.
- Identidad de la app configurable (`DICTADO_BUNDLE_ID`).
- Documentación: arquitectura, lecciones de macOS y calidad de la transcripción.
