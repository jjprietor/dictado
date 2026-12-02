// Ejecutable principal de Dictado.app: un intérprete de Python empotrado.
//
// Historia de por qué es así, para no repetir los dos intentos fallidos:
//
//   1. execv al python del venv. Funcionaba ejecutando el binario a mano, pero
//      NO al abrirlo con LaunchServices: al reemplazar execv la imagen del
//      proceso, LaunchServices da por terminada la app registrada y se lleva
//      por delante al intérprete.
//
//   2. Lanzar python como proceso hijo. Arrancaba bien, pero el `python3.12`
//      de Homebrew es un stub que re-ejecuta
//      `Python.framework/Resources/Python.app/Contents/MacOS/Python`. O sea que
//      el proceso acababa SIENDO Python.app: se registraba en LaunchServices
//      como `org.python.python`, salía "Python" en el Dock con su icono, y —lo
//      importante— TCC le pedía los permisos a Python, no a Dictado. Dar los
//      permisos a Dictado no servía de nada y el hotkey seguía muerto.
//
// La única forma de que el proceso sea Dictado es que Dictado sea el
// intérprete. Este binario enlaza libpython y arranca `dictado.main` dentro de
// sí mismo: un solo proceso, cuyo bundle es Dictado.app. LaunchServices y TCC
// ven Dictado, el Dock respeta LSUIElement, y los permisos de Micrófono,
// Accesibilidad y Monitorización de entrada quedan a su nombre.
//
// El venv se respeta apuntando `program_name` al python del venv: Python busca
// `pyvenv.cfg` junto al ejecutable declarado y de ahí deduce sys.prefix y los
// site-packages correctos. La ruta del proyecto viene de Info.plist
// (DictadoProjectRoot), grabada al compilar.

#import <Cocoa/Cocoa.h>
#include <Python.h>

static void die(NSString *message) {
    fprintf(stderr, "dictado: %s\n", message.UTF8String);
    // Lanzado desde Launchpad no hay stderr que mirar: sin diálogo, la app
    // simplemente "no abriría".
    NSAlert *alert = [[NSAlert alloc] init];
    alert.messageText = @"No se pudo iniciar Dictado";
    alert.informativeText = message;
    alert.alertStyle = NSAlertStyleCritical;
    [alert runModal];
    exit(1);
}

int main(int argc, char *argv[]) {
    @autoreleasepool {
        NSDictionary *info = NSBundle.mainBundle.infoDictionary;
        NSString *root = info[@"DictadoProjectRoot"];
        if (root.length == 0) {
            die(@"Info.plist no trae DictadoProjectRoot. Recompila con scripts/build_app.sh");
        }

        NSFileManager *fm = NSFileManager.defaultManager;
        NSString *venvPython = [root stringByAppendingPathComponent:@".venv/bin/python3.12"];
        if (![fm fileExistsAtPath:venvPython]) {
            die([NSString stringWithFormat:
                 @"No encuentro el venv en %@.\n\n¿Se movió el proyecto? Vuelve a ejecutar "
                 @"scripts/build_app.sh desde su nueva ubicación.", venvPython]);
        }
        if (![fm fileExistsAtPath:[root stringByAppendingPathComponent:@"dictado/main.py"]]) {
            die([NSString stringWithFormat:@"No encuentro el paquete dictado en %@", root]);
        }

        chdir(root.fileSystemRepresentation);
        setenv("HF_HUB_OFFLINE", "1", 1);   // modelos en caché: sin llamadas al Hub
        setenv("PYTHONUNBUFFERED", "1", 1); // log en tiempo real
        setenv("DICTADO_BUNDLED", "1", 1);
        // Garantiza `import dictado` sin depender de cómo el modo -m compone
        // sys.path[0] en un intérprete empotrado.
        setenv("PYTHONPATH", root.fileSystemRepresentation, 1);

        PyStatus status;
        PyConfig config;
        PyConfig_InitPythonConfig(&config);

        // Clave del venv: Python localiza `pyvenv.cfg` a partir del ejecutable
        // que se declara aquí. Apuntando al python del venv, sys.prefix y los
        // site-packages salen del venv aunque el binario real sea este.
        status = PyConfig_SetBytesString(&config, &config.program_name,
                                         venvPython.fileSystemRepresentation);
        if (PyStatus_Exception(status)) { PyConfig_Clear(&config); die(@"PyConfig program_name falló"); }

        // Equivalente a `python -m dictado.main`.
        status = PyConfig_SetBytesString(&config, &config.run_module, "dictado.main");
        if (PyStatus_Exception(status)) { PyConfig_Clear(&config); die(@"PyConfig run_module falló"); }

        // LaunchServices pasa argumentos propios (-psn_…); que Python no intente
        // interpretarlos como suyos.
        config.parse_argv = 0;
        config.install_signal_handlers = 1;

        status = Py_InitializeFromConfig(&config);
        PyConfig_Clear(&config);
        if (PyStatus_Exception(status)) {
            die([NSString stringWithFormat:@"No se pudo inicializar Python: %s",
                 status.err_msg ? status.err_msg : "(sin detalle)"]);
        }

        return Py_RunMain();
    }
}
