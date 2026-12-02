<p align="center">
  <img src="docs/img/app-icon.png" width="96" alt="Dictado">
</p>

<h1 align="center">Dictado</h1>

<p align="center">
  Dictado por voz <b>100% local</b> para macOS, pensado para español.<br>
  Mantén una tecla, habla, suelta: el texto aparece donde estés escribiendo.<br>
  Nada sale de tu Mac.
</p>

<p align="center">
  <img src="docs/img/hero.png" width="640" alt="La píldora de Dictado: grabando, transcribiendo y pegado">
</p>

<p align="center">
  <a href="#instalación">Instalación</a> ·
  <a href="docs/MODELOS.md">Qué modelo usar según tu RAM</a> ·
  <a href="docs/ARQUITECTURA.md">Arquitectura</a> ·
  <a href="docs/MACOS.md">Lecciones de macOS</a> ·
  <a href="#english">English</a>
</p>

---

## Qué hace

- **Dictado en cualquier app.** Mantén `⌥` derecho, habla y suelta. Se transcribe
  con Whisper en el Mac y se pega en la app que tenías delante, sin robarle el
  foco y devolviendo tu portapapeles a como estaba.
- **Español de verdad.** Idioma forzado, VAD obligatorio contra las alucinaciones
  de Whisper ("Gracias.", "Música") y un diccionario fonético para tus términos
  (`cuski` → `Kushki`). El code-switching español/inglés se respeta tal como lo
  dijiste.
- **Pulido con IA, opcional.** Un LLM local vía [Ollama](https://ollama.com) corrige
  puntuación, `¿?`, cifras y muletillas, o traduce todo a español o inglés. Si
  falla o tarda, se pega el texto sin pulir: nunca pierdes un dictado.
- **Reuniones.** Graba tu micrófono y el audio del Mac (Meet, Zoom, Teams…),
  separa quién habla y genera una transcripción y un acta en Markdown.
  Todo local.
- **Rápido.** ~0,3–0,4 s desde que sueltas la tecla hasta el texto pegado (sin
  pulido, medido en un M5 Pro).

## Cómo se ve

| Grabando | Procesando | Listo |
|---|---|---|
| ![](docs/img/pill-recording-dark.png) | ![](docs/img/pill-transcribing-dark.png) | ![](docs/img/pill-done-dark.png) |

La píldora aparece abajo al centro de la pantalla donde está el puntero: punto
rojo y cronómetro mientras grabas, onda que sigue tu voz, aviso si no se
escuchó nada. En la barra de menú, el icono se pone rojo y se mueve con tu voz
mientras grabas, así lo ves aunque estés en pantalla completa.

| Reposo | Grabando | Procesando | En pausa |
|---|---|---|---|
| ![](docs/img/status-idle-light.png) | ![](docs/img/status-recording-light.png) | ![](docs/img/status-processing-light.png) | ![](docs/img/status-paused-light.png) |

## Requisitos

- Mac con **Apple Silicon** (M1 o posterior). MLX no funciona en Intel.
- **macOS 14** o posterior.
- [Homebrew](https://brew.sh) y las Command Line Tools (`xcode-select --install`).
- **~8 GB de disco** para el entorno y Whisper, más el modelo de pulido si lo quieres.
- **RAM:** con 8 GB funciona el dictado; el pulido con IA pide 16 GB o más.
  Ver [docs/MODELOS.md](docs/MODELOS.md).

## Instalación

```bash
git clone https://github.com/jjprietor/dictado.git ~/code/dictado
cd ~/code/dictado
scripts/setup.sh
```

`setup.sh` comprueba los requisitos, instala Python 3.12, crea el entorno,
descarga Whisper y Silero, compila la app y su helper de audio, crea una
identidad de firma estable, **detecta tu RAM y te recomienda (y ofrece
descargar) el modelo de pulido adecuado**.

Después hay un paso que macOS no deja automatizar: **conceder los permisos**.
Abre Dictado desde Launchpad y acepta los diálogos, o actívalo en
*Ajustes → Privacidad y seguridad*:

| Permiso | Para qué |
|---|---|
| Monitorización de entrada | Oír el atajo de teclado |
| Accesibilidad | Pegar el texto (Cmd+V) |
| Micrófono | Grabar (se pide en el primer dictado) |
| Grabación de audio del sistema | Solo reuniones online (la pide *DictadoTap*) |

El menú **Permisos** de la app dice cuáles faltan y abre el panel correcto.

Para que arranque sola al iniciar sesión (y se relance si algo falla):

```bash
scripts/install_launchd.sh
```

### ¿Y si solo quiero el .app?

Todavía no hay un `.app` descargable. El bundle es un lanzador de unos 500 KB
que arranca el código de este repo, y depende del entorno y de los modelos
instalados en tu Mac. Distribuirlo como app independiente exigiría empaquetar
Python, MLX y torch (~5 GB) y firmarlo con un certificado Developer ID con
notarización. Está en la lista de ideas; si te interesa, abre un issue.

## Uso

| Acción | Cómo |
|---|---|
| Dictar | Mantén `⌥` derecho mientras hablas y suelta |
| Modo manos libres | Menú → **Atajo** → *Pulsar para empezar y parar* |
| Recuperar lo último | Menú → **Copiar último dictado** |
| Pulir / traducir | Menú → **Pulido con IA** (modo y modelo) |
| Grabar una reunión | Menú → **Reunión** → *online* o *presencial* |
| Pausar | Menú → **Dictado activado** |

La primera línea del menú siempre dice qué está pasando: cargando, listo,
escuchando, un permiso que falta o el último error.

### Reuniones

- **Online**: tu micrófono + el audio del Mac, en canales separados ("Yo" /
  "Ellos"). Usa audífonos: con parlantes el micrófono recoge a los demás (hay
  deduplicación, pero los canales limpios son mejores).
- **Presencial**: solo el micrófono.

En los dos casos, al generar el acta se separan los hablantes dentro de cada
canal con [Senko](https://github.com/narcotic-sh/senko) ("Hablante 1", "Hablante 2"…).

Cada reunión queda en `meetings/<fecha>/`: audio por canal, `transcript.md` y
`acta.md` (resumen, decisiones y tareas, generados con el modelo de pulido).
La transcripción es incremental: si la app se cierra a mitad de reunión, no se
pierde lo ya transcrito. `scripts/reprocess_meeting.py meetings/<fecha>`
re-transcribe una reunión sin tocar los originales.

## Configuración

| Archivo | Qué guarda | ¿Se versiona? |
|---|---|---|
| `config.yaml` | Valores por defecto documentados | Sí |
| `config.local.yaml` | Tus cambios (solo las claves que quieras pisar) | No |
| `state.yaml` | Lo que eliges desde el menú | No |
| `vocabulary.json` | Tus términos y reemplazos (parte de `vocabulary.example.json`) | No |
| `local.env` | `DICTADO_BUNDLE_ID` si quieres tu propia identidad de app | No |

Ejemplo de `config.local.yaml` para cambiar la tecla y el modelo:

```yaml
hotkey:
  key: cmd_r          # alt_r, alt_l, cmd_r, ctrl_r, f13…
cleanup:
  model: qwen3:8b
```

## Privacidad

- El audio se procesa en memoria y no se guarda: solo las reuniones, que tú
  inicias a mano, se escriben a disco (en `meetings/`, que no se versiona).
- Las únicas conexiones de red son a Ollama en `localhost` y, en la instalación,
  la descarga de los modelos desde Hugging Face y Ollama.
- El registro (`~/Library/Logs/Dictado.log`) incluye el texto de cada dictado,
  para depurar. Bórralo cuando quieras.

## Solución de problemas

| Síntoma | Qué mirar |
|---|---|
| La tecla no hace nada | Menú → **Permisos**. Si están bien, revisa el registro: menú → **Ver registro…** |
| El icono respira y no responde | Está cargando Whisper (unos segundos la primera vez) |
| Se pega texto sin pulir | Ollama no responde o el modelo no está instalado: menú → **Pulido con IA → Modelo** |
| "No se escuchó voz" | El VAD no detectó voz: revisa el micrófono de entrada en Ajustes → Sonido |
| Dicta en inglés lo que dijiste en español | Usa el motor **Whisper** (Parakeet traduce al inglés: ver [docs/CALIDAD.md](docs/CALIDAD.md)) |
| La app se cerró sola | Se relanza sola si usas `install_launchd.sh`. El registro tiene la traza; abre un issue con ella |

## Documentación

- [docs/MODELOS.md](docs/MODELOS.md) — qué modelo de voz y de pulido usar según tu RAM.
- [docs/ARQUITECTURA.md](docs/ARQUITECTURA.md) — el pipeline, los hilos y por qué cada pieza es como es.
- [docs/MACOS.md](docs/MACOS.md) — las trampas de macOS que costó resolver (útil si construyes algo parecido).
- [docs/CALIDAD.md](docs/CALIDAD.md) — Whisper vs Parakeet y los fallos medidos en reuniones reales.
- [CHANGELOG.md](CHANGELOG.md)

## Desarrollo

```bash
./run.sh                                   # la app desde la terminal (hereda los permisos de la terminal)
.venv/bin/python scripts/dev/dictate.py    # el pipeline en la terminal, con logs de cada etapa
.venv/bin/python scripts/render_ui.py      # regenera las capturas de docs/img sin dictar
scripts/build_app.sh --install             # reconstruye e instala Dictado.app
```

El código vive en `dictado/`. La app (`Dictado.app`) ejecuta directamente el
código del repo: para probar un cambio basta con reiniciarla, sin recompilar.

## Licencia

[MIT](LICENSE). Los modelos tienen sus propias licencias: Whisper (MIT), Silero
VAD (MIT), Parakeet (CC-BY-4.0), Qwen (Apache 2.0) y Gemma (Gemma Terms of Use).

---

## English

**Dictado** is a fully local push-to-talk dictation app for macOS (Apple
Silicon), tuned for Spanish but usable in any language Whisper supports. Hold
Right Option, speak, release: the text is transcribed on-device with Whisper
(MLX), optionally polished by a local LLM through Ollama, and pasted into the
frontmost app. It also records meetings (mic + system audio), separates
speakers and writes a Markdown transcript and summary, all offline.

Install with `scripts/setup.sh`: it detects your RAM and suggests a polishing
model (see [docs/MODELOS.md](docs/MODELOS.md) for the table). The UI is in
Spanish. [docs/MACOS.md](docs/MACOS.md) collects the hard-won macOS lessons:
embedding Python so that TCC sees your app instead of "Python", why ad-hoc
signing silently drops permissions on every rebuild, the system-audio tap that
returns zeros unless it's launched through LaunchServices, and a pynput crash
on macOS 26. Worth reading if you're building a menu bar app in Python.
