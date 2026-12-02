# Qué modelo usar según tu RAM

Dictado usa dos modelos, y los dos viven en la memoria unificada de tu Mac:

1. **Voz → texto** (Whisper, vía MLX): siempre cargado, ~1,6 GB.
2. **Pulido con IA** (un LLM vía Ollama, opcional): corrige puntuación, signos
   `¿?`, cifras y muletillas, o traduce. Se queda residente para responder en
   menos de un segundo.

La regla práctica: **Whisper + el modelo de pulido no deberían pasar de ~la
mitad de tu RAM**. El resto lo necesitan macOS, el navegador y tus apps; si el
Mac empieza a usar swap, el pulido se vuelve lento y deja de llegar a tiempo
(a los 3 s se pega el texto sin pulir).

## Recomendación rápida

| RAM | Pulido con IA | Descarga | Comentario |
|---|---|---|---|
| **8 GB** | Desactivado | — | El dictado funciona perfecto sin pulido. Si quieres probar: `qwen3:1.7b` (1,4 GB) |
| **16 GB** | `qwen3:4b-instruct` | 2,5 GB | **Default.** Sin modo de razonamiento, responde rápido |
| **24 GB** | `qwen3:8b` | 5,2 GB | Mejor con frases largas y code-switching. Alternativa: `gemma3:12b` (8,2 GB) |
| **32–36 GB** | `qwen3:14b` | 9,3 GB | Si no tienes mucho más abierto: `qwen3:30b-a3b-instruct-2507-q4_K_M` (19 GB, MoE, muy rápido por token) |
| **48 GB o más** | `qwen3.6:35b-a3b` | 23 GB | **El único medido a fondo** (ver abajo). MoE con ~3B parámetros activos: calidad de modelo grande a velocidad de modelo pequeño |

`scripts/setup.sh` detecta tu RAM y te propone la fila que corresponde.

```bash
ollama pull qwen3:4b-instruct      # descarga el modelo
```

Después elígelo en el menú **Pulido con IA → Modelo**: la lista sale de los
modelos instalados en Ollama. Al cambiar, Dictado descarga de la RAM el modelo
anterior (si no, quedarían los dos cargados).

### Qué está medido y qué no

Honestidad sobre la tabla: el desarrollo se hizo en un **MacBook Pro M5 Pro de
48 GB** con `qwen3.6:35b-a3b`, y esas son las únicas cifras medidas:

| Medición (M5 Pro, 48 GB) | Valor |
|---|---|
| Pulido de 1–3 frases, modelo ya cargado | 0,6–1,1 s |
| Whisper large-v3-turbo, dictado corto | ~170–280 ms |
| Soltar la tecla → texto pegado, sin pulido | 0,28–0,43 s |
| Memoria de la app con Whisper cargado | ~1,8 GB |

Las demás filas son recomendaciones por tamaño, no mediciones. Si pruebas
alguna en tu Mac, un issue o PR con tus números (modelo, chip, RAM, latencia)
es muy bienvenido.

### Qué pedirle al modelo de pulido

- **Que sea "instruct", o que permita desactivar el razonamiento.** Dictado
  envía `think: false`. Los modelos que solo razonan (`*-thinking`) gastan
  segundos pensando antes de responder.
- **Que hable bien español.** Qwen 3 / 3.6 y Gemma 3 lo hacen bien. Los modelos
  de 1–2B tienden a reescribir o a traducir sin que se lo pidas; para eso hay
  dos guardas que devuelven el texto original si la salida cambia de idioma o
  de largo de forma sospechosa (`dictado/cleanup.py`).
- **Que no sea gigante.** Un dictado son 1–3 frases: un modelo de 70B no corrige
  mejor la puntuación, solo tarda más.

Las actas de reunión también usan este modelo, con contexto largo
(`meeting.acta_num_ctx`, 40k tokens por defecto). Con modelos de ≤4B el acta
sale más pobre; si te importan las actas, sube un escalón.

## Voz → texto

| Motor | Modelo | Memoria | Cuándo usarlo |
|---|---|---|---|
| **Whisper large-v3 turbo** | `mlx-community/whisper-large-v3-turbo` | ~1,6 GB | **Default, cualquier RAM.** Mejor relación calidad/velocidad |
| Whisper turbo cuantizado | `mlx-community/whisper-large-v3-turbo-q4` | ~0,5 GB | Macs de 8 GB muy justos de memoria (no medido) |
| Whisper medium | `mlx-community/whisper-medium-mlx` | ~1,5 GB | Sin ventaja real sobre turbo; solo si turbo te da problemas |
| Whisper small | `mlx-community/whisper-small-mlx` | ~0,5 GB | Equipos con poca memoria; peor con nombres propios |
| Parakeet TDT v3 | `mlx-community/parakeet-tdt-0.6b-v3` | ~1,2 GB | **Solo inglés.** ~70 ms en vez de ~240 ms, pero traduce el español al inglés |

Para cambiar el modelo de Whisper, en `config.local.yaml`:

```yaml
stt:
  models:
    whisper: mlx-community/whisper-large-v3-turbo-q4
```

Por qué Whisper y no Parakeet, con datos: [CALIDAD.md](CALIDAD.md).

## Sin Ollama

Todo funciona sin Ollama: el dictado se pega tal como lo transcribe Whisper,
que ya trae puntuación y mayúsculas razonables, y pasa por tu diccionario
(`vocabulary.json`). Lo que se pierde es la corrección fina (`¿?`, cifras,
muletillas), la traducción y las actas de reunión.
