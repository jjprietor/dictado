# Arquitectura

## El camino de un dictado

```mermaid
flowchart LR
    K["⌥ derecho<br/>(event tap)"] --> M["Micrófono<br/>16 kHz mono"]
    M --> T["Recorte de silencio<br/>+ normalización"]
    T --> V{"¿Hay voz?<br/>Silero VAD"}
    V -- no --> X["Aviso: no se<br/>escuchó voz"]
    V -- sí --> W["Whisper<br/>(MLX)"]
    W --> D["Diccionario<br/>fonético"]
    D --> L["Pulido LLM<br/>(Ollama, opcional)"]
    L --> P["Pegar con Cmd+V<br/>+ restaurar portapapeles"]
```

| Etapa | Módulo | Notas |
|---|---|---|
| Atajo | `dictado/hotkey.py` | pynput con dos parches para macOS 26 (ver [MACOS.md](MACOS.md)) |
| Captura | `dictado/audio.py` | El stream se crea una vez; cada dictado solo lo arranca y lo para |
| VAD | `dictado/vad.py` | Obligatorio: es lo único que frena las alucinaciones de Whisper |
| Voz → texto | `dictado/stt/` | Whisper con idioma forzado; Parakeet como alternativa solo inglés |
| Diccionario | `dictado/vocab.py` | Reemplazos literales + corrección por similitud fonética en español |
| Pulido | `dictado/cleanup.py` | Fail-open: cualquier error o demora → texto sin pulir |
| Pegado | `dictado/inject.py` | Snapshot de todos los tipos del portapapeles y restauración si nadie lo tocó |
| Orquestación | `dictado/pipeline.py` | Una función, un dictado; deja `last_outcome` para la UI |

## Principio: nunca perder un dictado

Cada etapa opcional falla "hacia abierto":

- Si Silero no carga, el VAD deja pasar todo.
- Si Ollama no responde en `timeout_s` (3 s), se pega el texto de Whisper.
- Si el LLM devuelve algo de largo sospechoso (menos del 30 % o más del 250 %
  del original) o cambió de idioma sin que se lo pidieras, se descarta.
- Si la píldora no se puede construir, la app sigue sin ella.

El peor caso siempre es "texto sin pulir", nunca "no pasó nada".

## Hilos

```mermaid
flowchart TB
    subgraph main["Hilo principal (Cocoa)"]
      UI["Timer 60 fps<br/>píldora + icono + menú"]
      WD["Watchdog 5 s<br/>mic, permisos, atajo, modelos"]
      CB["Callbacks del menú"]
    end
    TAP["Hilo pynput<br/>(event tap)"] -- "encola start/stop" --> ACTL["audio-ctl<br/>(1 worker, en orden)"]
    ACTL -- "audio" --> Q[("cola")]
    Q --> WK["worker<br/>Pipeline.process()"]
    INIT["init<br/>carga Whisper, warmup"] -.-> main
    WK -. "estado / flash" .-> UI
```

Las reglas que evitan los bloqueos y cierres:

1. **Solo el hilo principal toca Cocoa.** Los demás hilos escriben atributos
   (`_state`, `_say()`, `widget.flash()`) y el timer de la UI los pinta.
2. **El callback del atajo no hace trabajo.** Si tarda, macOS desactiva el event
   tap sin avisar y la tecla deja de responder. Arrancar el micrófono puede
   tardar cientos de ms, así que se delega al hilo `audio-ctl`.
3. **Los callbacks del menú capturan toda excepción.** Una excepción que sube
   hasta Cocoa cierra el proceso entero.
4. **El watchdog solo actúa en reposo**: reconstruye un micrófono que dejó de
   entregar audio (cambio de dispositivo, AirPods, iPhone por Continuity),
   recrea el listener si murió y vigila los permisos.

## La interfaz

- **Píldora** (`dictado/widget.py`): un `NSPanel` que no se activa (no le roba
  el foco a tu app) y que deja pasar los clics. Todo se dibuja en una sola
  vista: fondo, sombra, onda, cronómetro, brillo del texto. Las animaciones
  son suavizados exponenciales calculados en cada fotograma, sin Core
  Animation, así que un cambio de fase a mitad de una animación nunca deja un
  estado colgado.
- **Icono de la barra** (`dictado/statusicon.py`): imagen plantilla en reposo
  (macOS la tiñe según el tema); en rojo y animada con el nivel del micrófono
  mientras graba.
- **Menú** (`dictado/menubar.py`): rumps con SF Symbols y subtítulos nativos
  (macOS 14.4+). La primera línea siempre dice el estado actual.
- `scripts/render_ui.py` dibuja la píldora y el icono fuera de pantalla con las
  mismas clases: sirve para revisar el diseño y para las capturas de esta
  documentación.

## Latencia

Medida en un M5 Pro, desde que se suelta la tecla hasta el texto pegado, sin
pulido:

| Dictado de | VAD | Whisper | Pegado | Total |
|---|---|---|---|---|
| 2 s | 50 ms | 167 ms | ~63 ms | **~0,28 s** |
| 5 s | 61 ms | 276 ms | ~63 ms | **~0,40 s** |
| 20 s | 110 ms | 257 ms | ~63 ms | **~0,43 s** |

Whisper procesa siempre una ventana de 30 s, así que su coste es casi fijo:
un dictado largo sale casi tan rápido como uno corto. El pulido con
`qwen3.6:35b-a3b` suma 0,6–1,1 s.

## Reuniones

`dictado/meeting.py` graba en continuo, con un WAV por canal (micrófono y
audio del sistema), y transcribe por segmentos cortados por el VAD hacia
`transcript.jsonl`, que se va escribiendo durante la reunión. Al detener:

1. Se eliminan los ecos del micrófono que repiten lo que dice el otro canal
   (decide por nivel relativo a la mediana de cada canal).
2. Se unen los turnos seguidos del mismo canal.
3. Senko separa hablantes dentro de cada canal.
4. Se genera `acta.md` con el modelo de pulido (en dos pasos si la reunión es
   larga: notas por tramo y luego síntesis).
5. Los WAV se comprimen a FLAC sin pérdida.

El audio del sistema lo captura un helper en Swift (`native/dictado-tap.swift`,
Core Audio process tap) empaquetado como `DictadoTap.app`.

## Empaquetado

`Dictado.app` no lleva el código dentro: su ejecutable
(`native/dictado-launcher.m`) enlaza `libpython`, apunta al venv del repo y
arranca `dictado.main` en el mismo proceso. Así macOS ve un solo proceso,
"Dictado", al que se le conceden los permisos. Por qué no sirve hacerlo de
otra forma: [MACOS.md](MACOS.md).
