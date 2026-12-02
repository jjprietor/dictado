// dictado-tap: captura el audio del sistema (Core Audio process tap) y escribe
// PCM int16 LE mono a stdout, remuestreado a la tasa pedida (default 16000 Hz).
// Logs a stderr. Se detiene con SIGINT/SIGTERM.
//
// Uso:  dictado-tap [--sample-rate 16000]
//
// Requiere macOS 14.2+ y el permiso "Grabación de audio del sistema"
// (Privacidad y seguridad → Grabación de pantalla y audio del sistema).
// Basado en la API documentada: CATapDescription + AudioHardwareCreateProcessTap
// + dispositivo agregado con el tap como sub-tap.

import AVFoundation
import CoreAudio
import Foundation

func log(_ msg: String) {
    FileHandle.standardError.write(("[dictado-tap] " + msg + "\n").data(using: .utf8)!)
}

func fail(_ msg: String) -> Never {
    log("ERROR: " + msg)
    exit(1)
}

// --- argumentos ---
var outRate = 16000.0
var outPath: String? = nil  // FIFO/archivo; sin él, stdout
var args = CommandLine.arguments.dropFirst().makeIterator()
while let a = args.next() {
    switch a {
    case "--sample-rate":
        guard let v = args.next(), let r = Double(v) else { fail("--sample-rate requiere un número") }
        outRate = r
    case "--out":
        guard let v = args.next() else { fail("--out requiere una ruta") }
        outPath = v
    case "--log":
        // Bajo `open -a` el stderr se pierde: redirigirlo a un archivo.
        guard let v = args.next() else { fail("--log requiere una ruta") }
        freopen(v, "a", stderr)
    default:
        fail("argumento desconocido: \(a)")
    }
}

// --- helpers de propiedades Core Audio ---
func getObjectProperty<T>(_ objectID: AudioObjectID, _ selector: AudioObjectPropertySelector, _ value: inout T) -> OSStatus {
    var address = AudioObjectPropertyAddress(
        mSelector: selector,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain
    )
    var size = UInt32(MemoryLayout<T>.size)
    return AudioObjectGetPropertyData(objectID, &address, 0, nil, &size, &value)
}

// UID del dispositivo de salida por defecto (será el main sub-device del agregado).
var defaultOutput = AudioObjectID(kAudioObjectUnknown)
var err = getObjectProperty(AudioObjectID(kAudioObjectSystemObject), kAudioHardwarePropertyDefaultOutputDevice, &defaultOutput)
guard err == noErr, defaultOutput != kAudioObjectUnknown else { fail("no pude obtener el dispositivo de salida (err \(err))") }

var outputUIDRef: CFString = "" as CFString
err = getObjectProperty(defaultOutput, kAudioDevicePropertyDeviceUID, &outputUIDRef)
guard err == noErr else { fail("no pude leer el UID del dispositivo de salida (err \(err))") }
let outputUID = outputUIDRef as String
log("dispositivo de salida: \(outputUID)")

// --- process tap global mono (todo el audio del sistema, ya mezclado a mono) ---
let tapDescription = CATapDescription(monoGlobalTapButExcludeProcesses: [])
tapDescription.name = "dictado-tap"
tapDescription.isPrivate = true
tapDescription.muteBehavior = .unmuted  // el usuario sigue escuchando su audio

var tapID = AudioObjectID(kAudioObjectUnknown)
err = AudioHardwareCreateProcessTap(tapDescription, &tapID)
guard err == noErr, tapID != kAudioObjectUnknown else {
    fail("AudioHardwareCreateProcessTap falló (err \(err)) — ¿falta el permiso de Grabación de audio del sistema?")
}
log("tap creado (id \(tapID))")

// --- dispositivo agregado privado: salida real como main + nuestro tap ---
let aggregateUID = UUID().uuidString
let description: [String: Any] = [
    kAudioAggregateDeviceNameKey: "dictado-tap-agg",
    kAudioAggregateDeviceUIDKey: aggregateUID,
    kAudioAggregateDeviceMainSubDeviceKey: outputUID,
    kAudioAggregateDeviceIsPrivateKey: true,
    kAudioAggregateDeviceTapAutoStartKey: true,
    kAudioAggregateDeviceSubDeviceListKey: [
        [kAudioSubDeviceUIDKey: outputUID]
    ],
    kAudioAggregateDeviceTapListKey: [
        [
            kAudioSubTapUIDKey: tapDescription.uuid.uuidString,
            kAudioSubTapDriftCompensationKey: true,
        ]
    ],
]

var aggregateID = AudioObjectID(kAudioObjectUnknown)
err = AudioHardwareCreateAggregateDevice(description as CFDictionary, &aggregateID)
guard err == noErr, aggregateID != kAudioObjectUnknown else {
    AudioHardwareDestroyProcessTap(tapID)
    fail("AudioHardwareCreateAggregateDevice falló (err \(err))")
}
log("dispositivo agregado creado (id \(aggregateID))")

// --- formato del tap → formato de salida ---
var asbd = AudioStreamBasicDescription()
err = getObjectProperty(tapID, kAudioTapPropertyFormat, &asbd)
guard err == noErr else { fail("no pude leer el formato del tap (err \(err))") }
guard let tapFormat = AVAudioFormat(streamDescription: &asbd) else { fail("formato del tap inválido") }
log("formato del tap: \(asbd.mSampleRate) Hz, \(asbd.mChannelsPerFrame) canal(es)")

guard let outFormat = AVAudioFormat(
    commonFormat: .pcmFormatInt16, sampleRate: outRate, channels: 1, interleaved: true
) else { fail("no pude crear el formato de salida") }
guard let converter = AVAudioConverter(from: tapFormat, to: outFormat) else {
    fail("no pude crear el conversor \(asbd.mSampleRate) → \(outRate)")
}

// --- acumulador entre el hilo de audio (IOProc) y el hilo que drena a stdout ---
let lock = NSLock()
var pending: [AVAudioPCMBuffer] = []

var debugCallbacks = 0
var procID: AudioDeviceIOProcID?
err = AudioDeviceCreateIOProcIDWithBlock(&procID, aggregateID, nil) { _, inInputData, _, _, _ in
    // Hilo de audio: copiar y salir, nada más.
    if debugCallbacks < 3 {
        debugCallbacks += 1
        let abl = UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating: inInputData))
        var desc = "callback #\(debugCallbacks): \(abl.count) buffer(s)"
        for (i, b) in abl.enumerated() {
            var peak: Float = 0
            if let data = b.mData?.assumingMemoryBound(to: Float.self) {
                let n = Int(b.mDataByteSize) / 4
                for j in 0..<min(n, 4096) { peak = max(peak, abs(data[j])) }
            }
            desc += " | buf\(i): \(b.mNumberChannels)ch \(b.mDataByteSize)B peak=\(peak)"
        }
        log(desc)
    }
    guard let buffer = AVAudioPCMBuffer(pcmFormat: tapFormat, bufferListNoCopy: inInputData, deallocator: nil),
          buffer.frameLength > 0,
          let copy = AVAudioPCMBuffer(pcmFormat: tapFormat, frameCapacity: buffer.frameLength)
    else { return }
    copy.frameLength = buffer.frameLength
    for ch in 0..<Int(tapFormat.channelCount) {
        if let src = buffer.floatChannelData?[ch], let dst = copy.floatChannelData?[ch] {
            dst.update(from: src, count: Int(buffer.frameLength))
        }
    }
    lock.lock()
    pending.append(copy)
    lock.unlock()
}
guard err == noErr, procID != nil else { fail("AudioDeviceCreateIOProcIDWithBlock falló (err \(err))") }

err = AudioDeviceStart(aggregateID, procID)
guard err == noErr else { fail("AudioDeviceStart falló (err \(err)) — ¿falta el permiso?") }
log("capturando… (PCM int16 LE mono @ \(Int(outRate)) Hz por stdout)")

// --- limpieza ordenada ---
var running = true
let stop: @convention(c) (Int32) -> Void = { _ in running = false }
signal(SIGINT, stop)
signal(SIGTERM, stop)

// --- drenado: convertir y escribir cada ~100 ms ---
// Con --out (FIFO): permite lanzar vía LaunchServices (`open -a`), donde el
// helper es su PROPIO proceso responsable ante TCC y el prompt de "Grabación
// de audio del sistema" puede aparecer con nuestra descripción de uso.
let stdout: FileHandle
if let path = outPath {
    // Abrir un FIFO para escritura bloquea hasta que el lector (Python) abra
    // su lado — sincronización de arranque gratis.
    guard let fh = FileHandle(forWritingAtPath: path) else { fail("no pude abrir --out \(path)") }
    stdout = fh
    log("escribiendo a \(path)")
} else {
    stdout = FileHandle.standardOutput
}
while running {
    usleep(100_000)
    lock.lock()
    let buffers = pending
    pending = []
    lock.unlock()
    guard !buffers.isEmpty else { continue }

    for inBuffer in buffers {
        let capacity = AVAudioFrameCount(Double(inBuffer.frameLength) * outRate / tapFormat.sampleRate) + 64
        guard let outBuffer = AVAudioPCMBuffer(pcmFormat: outFormat, frameCapacity: capacity) else { continue }
        var fed = false
        var convError: NSError?
        converter.convert(to: outBuffer, error: &convError) { _, status in
            if fed {
                status.pointee = .noDataNow
                return nil
            }
            fed = true
            status.pointee = .haveData
            return inBuffer
        }
        if let e = convError {
            log("conversión falló: \(e.localizedDescription)")
            continue
        }
        if outBuffer.frameLength > 0, let data = outBuffer.int16ChannelData?[0] {
            stdout.write(Data(bytes: data, count: Int(outBuffer.frameLength) * 2))
        }
    }
}

log("deteniendo…")
AudioDeviceStop(aggregateID, procID)
if let p = procID { AudioDeviceDestroyIOProcID(aggregateID, p) }
AudioHardwareDestroyAggregateDevice(aggregateID)
AudioHardwareDestroyProcessTap(tapID)
log("listo")
