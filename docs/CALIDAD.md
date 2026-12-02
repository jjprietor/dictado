# Calidad de la transcripción

Decisiones tomadas midiendo sobre unas 10 horas de reuniones reales en
español chileno, con mucho code-switching hacia el inglés.

## Por qué Whisper y no Parakeet

Parakeet-TDT v3 es rápido (~70 ms por dictado) y transcribe bien el inglés.
Pero con el español no transcribía: **traducía al inglés**. Era determinista:
el mismo audio daba el mismo fallo, sin importar el acento.

La firma inconfundible son las palabras a medio traducir, que un error de
transcripción no produce: `ingreas one`, `suelen serve`, `pasarella`.
Afectaba a entre el **8 % y el 31 % de los segmentos**, según la reunión.

La API de `parakeet-mlx` no expone control de idioma, así que no hay
configuración que lo arregle. Whisper sí lo permite con dos ajustes:
`language="es"` y `task="transcribe"`. En una reunión de 19 minutos, el
inglés espurio bajó del **30,8 % al 0,0 %** de los segmentos y se transcribió
**un 16 % más** de contenido real.

Parakeet sigue en el menú como motor "solo inglés".

## Las dos alucinaciones de Whisper

**Sobre silencio** escribe "Gracias.", "Música" o "Gracias por ver el video".
Sus propios umbrales no lo detectan: `no_speech_prob` vale **0,000 incluso
sobre ceros exactos**. Silero VAD acertó en el 100 % de los clips problemáticos
y cuesta ~145 ms por cada 45 s de audio. Por eso el VAD es obligatorio
(`dictado/vad.py`): un toque accidental de la tecla no debe escribir
"Gracias." en tu documento.

**Bucles de repetición**: al reprocesar una reunión aparecieron 9 segmentos con
"están" repetido 223 veces, unas 2.000 palabras inventadas que el acta se
tragaba como contenido. `is_degenerate()` en `dictado/stt/whisper_mlx.py`
descarta esos segmentos.

## Lo que se arregló en las reuniones

1. **Traducción espuria** (8–31 % de los segmentos) → Whisper con idioma forzado.
2. **Eco de los parlantes**: entre el 13 % y el 16 % de los segmentos aparecían
   duplicados y atribuidos a los dos lados. Decidir por canal ("el audio del
   sistema siempre gana") fallaba en ambos sentidos. `dedup_crosstalk()` decide
   por nivel relativo a la mediana de cada canal (el hablante real suena a su
   nivel habitual; el eco llega atenuado) y, si empatan, por contenido.
3. **Segmentos basura**: entre el 18 % y el 31 % tenían 3 palabras o menos,
   alucinadas sobre casi-silencio. Se arregló segmentando por VAD en vez de con
   un umbral de energía fijo.
4. **Canal muerto sin aviso**: el tap del sistema murió al primer minuto de una
   reunión y entregó ceros los 35 minutos restantes. Un pico inicial de
   amplitud desactivaba el detector. Ahora se vigila la racha de ceros durante
   la reunión (aviso a los 60 s).

Además, los turnos seguidos del mismo canal se unen para que la transcripción
se lea como una conversación, y el acta de reuniones largas se genera en dos
pasos: una reunión de 90 minutos no cabe con holgura en una sola ventana de
contexto.

## Decisiones de diseño

- **La grabación empieza al presionar, sin esperar.** Así no se corta la
  primera palabra y no hace falta un pre-buffer (que exigiría el micrófono
  siempre encendido). Costo: si usas `⌥` derecho para escribir caracteres
  (AltGr), cada combinación dispara una grabación que se descarta por corta.
  Si te molesta, cambia `hotkey.key`, por ejemplo a `f13`.
- **Nunca se cortan las pausas internas.** Solo se recorta el silencio de los
  bordes: Whisper necesita el contexto prosódico.
- **El pulido no traduce en modo "mantener idiomas"**, y si lo hace igual (pasa
  con dictados muy mezclados), una guarda barata compara palabras funcionales
  de cada idioma y devuelve el texto original.

## Validar un cambio contra audio real

```bash
.venv/bin/python scripts/reprocess_meeting.py meetings/<fecha>
```

Re-transcribe una reunión ya grabada sin tocar los originales (escribe
`transcript.v2.*` y `acta.v2.md`). Sirve para comparar un cambio del pipeline
contra audio real antes de darlo por bueno.
