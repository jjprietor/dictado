# Lecciones de macOS

Lo que costó resolver construyendo una app de barra de menú en Python que
escucha el teclado, graba y pega texto. Si estás haciendo algo parecido,
probablemente te ahorre varios días.

## 1. Para que macOS vea tu app y no "Python", empotra el intérprete

Los permisos (TCC) se conceden al **proceso responsable**. Hubo tres intentos:

1. **`execv` al python del venv.** Funciona a mano, pero no lanzado por
   LaunchServices (doble clic, Launchpad, `open`). Al reemplazar la imagen del
   proceso, LaunchServices da por terminada la app y se lleva al intérprete.
2. **Python como proceso hijo.** El `bin/python3.12` de Homebrew es un stub que
   vuelve a ejecutar `Python.framework/.../Python.app`. El proceso acaba siendo
   Python.app: sale "Python" en el Dock, se registra como `org.python.python` y
   TCC le pide los permisos a Python. Concedérselos a tu app no sirve de nada.
3. **Python empotrado** ✅ — `native/dictado-launcher.m`: el ejecutable del bundle
   enlaza `libpython` y arranca el módulo dentro de sí mismo. Apuntar
   `PyConfig.program_name` al python del venv hace que se respete `pyvenv.cfg`
   (y con él `sys.prefix` y los site-packages).

## 2. La firma ad-hoc borra los permisos en cada build, sin avisar

Con `codesign -s -`, el *designated requirement* sale del hash del binario.
Al recompilar cambia, macOS lo trata como otra app y **todos los permisos
concedidos dejan de valer en silencio**: la app arranca normal y la tecla no
hace nada.

La solución es firmar con un certificado: Apple Development si tienes uno, o
uno autofirmado (`scripts/make_signing_cert.sh`). Ojo: `security find-identity
-p codesigning` **no lista** los certificados autofirmados (no están en la
cadena de confianza), pero `codesign` sí los usa. `scripts/build_app.sh` busca
el certificado, no la identidad.

## 3. Los permisos del teclado fallan en silencio

Sin *Monitorización de entrada* o sin *Accesibilidad*, pynput arranca sin
error y simplemente no recibe eventos. Hay que consultar el estado real
(`AXIsProcessTrusted`, `IOHIDCheckAccess`), pedirlo activamente
(`AXIsProcessTrustedWithOptions`, `IOHIDRequestAccess`, que muestran el diálogo
del sistema) y mostrarlo en la UI. Ver `dictado/permissions.py`.

Lanzada por LaunchServices, la app tampoco hereda el stdout de launchd: sin un
log propio (`~/Library/Logs/Dictado.log`), cualquier error se pierde.

## 4. pynput en macOS 26: cierre intermitente con SIGTRAP

El `Listener` de pynput lee la distribución del teclado
(`TSMGetInputSourceProperty`) **desde su propio hilo**. En macOS 26 esa API
exige la cola principal y `dispatch_assert_queue` mata el proceso:

```
EXC_BREAKPOINT (SIGTRAP)
_dispatch_assert_queue_fail
islGetInputSourceListWithAdditions
TSMGetInputSourceProperty
```

No falla siempre: depende de la caché de input sources de HIToolbox. En la
práctica la app se cerraba **"a veces"**: al cambiar el modo del atajo o
cuando el watchdog recreaba el listener.

Arreglo (`dictado/hotkey.py`): leer el contexto del teclado una vez en el hilo
principal (`prime_keycode_context()`) y usar una subclase del Listener que lo
reutiliza en vez de llamar a `keycode_context()` en su hilo.

## 5. macOS desactiva el event tap si tu callback tarda

Si el callback de un `CGEventTap` se demora, macOS lo desactiva
(`kCGEventTapDisabledByTimeout`) y envía un evento especial. pynput no lo
reactiva: el hilo sigue vivo, así que ningún watchdog lo detecta, y la tecla
deja de funcionar hasta reiniciar.

Dos medidas: el callback no hace trabajo (arrancar el micrófono puede tardar
cientos de ms durante un cambio de dispositivo; se delega a otro hilo), y la
subclase del Listener captura los eventos `0xFFFFFFFE` / `0xFFFFFFFF` y vuelve a
llamar a `CGEventTapEnable`.

## 6. Capturar el audio del sistema: lanzarlo vía LaunchServices

Un process tap de Core Audio ejecutado como subproceso directo **entrega ceros**:
sin diálogo de permiso y sin error. TCC necesita un bundle propio lanzado por
LaunchServices: `open -na DictadoTap.app --args …`, con la salida por una FIFO.
El permiso "Grabación de audio del sistema" queda asociado a ese bundle.

Y hay que vigilar el canal durante la reunión: un tap que muere entrega ceros
exactos para siempre. Una racha de 60 s de ceros dispara un aviso.

## 7. Una ventana flotante que no robe el foco

El dictado termina con un Cmd+V sintético hacia la app activa. Si la píldora se
lleva el foco al aparecer, el texto se pega en ningún sitio. Las tres piezas:

- `NSPanel` con `NSWindowStyleMaskNonactivatingPanel`.
- `orderFrontRegardless()`, nunca `makeKeyAndOrderFront_`.
- `setIgnoresMouseEvents_(True)`.

## 8. Detalles de pyobjc y rumps

- **Todo método de una subclase de `NSView` se convierte en selector ObjC.** Un
  helper de Python necesita `@objc.python_method` o la clase falla al importar.
- **Una excepción dentro de un callback de Cocoa cierra la app.** Los callbacks
  de menú capturan todo.
- **`ctx.CGContext()` devuelve un puntero opaco si no importaste `Quartz`**
  antes. Las funciones CG no lo aceptan.
- **`NSGradient` ignora `setCompositingOperation_` de AppKit**: dibuja con
  `CGContextDrawLinearGradient`. Para máscaras, usa `CGContextSetBlendMode`.
- **`NSImage.imageWithSize_flipped_drawingHandler_`** dibuja a la resolución de
  cada pantalla: un solo icono nítido en Retina y en monitores 1x.
- **`NSMenuItem.setSubtitle_`** existe desde macOS 14.4: compruébalo con
  `respondsToSelector_`.

## 9. Audio

- **err -50 de PortAudio** cuando cambia el dispositivo por defecto (el
  micrófono del iPhone por Continuity entra y sale): el stream queda vivo pero
  mudo. Se cura con `sd._terminate(); sd._initialize()` y un stream nuevo. La
  app detecta los dictados que no capturaron nada y reconstruye en reposo.
- **Crear un `InputStream` cuesta ~100 ms**; arrancar uno existente, casi nada.
  Se crea una vez y se arranca y para en cada dictado. El indicador naranja del
  micrófono solo aparece mientras grabas.

## 10. Instancia única

`flock` sobre un archivo de lock, no `pgrep` (dos instancias lanzadas a la vez
se veían entre sí y salían las dos). Y **nunca borres el archivo de lock**: el
segundo proceso crearía un inodo nuevo y conseguiría su propio lock.
