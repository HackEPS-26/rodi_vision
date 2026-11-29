// Rodi Vision · medida de la banda de rodadura con el LiDAR del iPhone (ARKit sceneDepth).
//
// Plugin de Capacitor "TreadScan":
//   isAvailable() -> { available }            (iPhone/iPad con LiDAR)
//   scan()        -> { image, distance_mm, mm_per_px, zones_mm{inner,center,outer},
//                      noise_mm, confidence, profile_mm[], valid_ratio, frames }
//
// Cómo mide: promedia ~20 mapas de profundidad del LiDAR, ajusta una superficie cuadrática a la
// banda dentro de la guía (compensa la curvatura del neumático) y se queda con el relieve que
// sobra. Promediando a lo largo de la circunferencia sale el perfil de lado a lado de la banda:
// los surcos son valles. En cada tercio (interior, centro, exterior) la profundidad es la
// diferencia entre lo alto de los tacos y el fondo de los surcos.
// El LiDAR tiene poca resolución para surcos de 2-8 mm: es una AYUDA que la IA contrasta con la foto.

import ARKit
import Capacitor
import SceneKit
import UIKit

// MARK: - Registro del plugin (el storyboard usa este controlador)

class MainViewController: CAPBridgeViewController {
    override open func capacitorDidLoad() {
        bridge?.registerPluginInstance(TreadScanPlugin())
    }
}

@objc(TreadScanPlugin)
public class TreadScanPlugin: CAPPlugin, CAPBridgedPlugin {
    public let identifier = "TreadScanPlugin"
    public let jsName = "TreadScan"
    public let pluginMethods: [CAPPluginMethod] = [
        CAPPluginMethod(name: "isAvailable", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "scan", returnType: CAPPluginReturnPromise),
    ]

    @objc func isAvailable(_ call: CAPPluginCall) {
        call.resolve(["available": ARWorldTrackingConfiguration.supportsFrameSemantics(.sceneDepth)])
    }

    @objc func scan(_ call: CAPPluginCall) {
        guard ARWorldTrackingConfiguration.supportsFrameSemantics(.sceneDepth) else {
            call.reject("Este dispositivo no tiene LiDAR")
            return
        }
        DispatchQueue.main.async {
            let vc = TreadScanViewController()
            vc.modalPresentationStyle = .fullScreen
            vc.onFinish = { result in
                vc.dismiss(animated: true)
                if let result = result { call.resolve(result) } else { call.reject("Cancelado") }
            }
            self.bridge?.viewController?.present(vc, animated: true)
        }
    }
}

// MARK: - Pantalla de captura

final class TreadScanViewController: UIViewController, ARSessionDelegate {
    var onFinish: (([String: Any]?) -> Void)?

    private let sceneView = ARSCNView()
    private let guide = UIView()
    private let hint = UILabel()
    private let distanceLabel = UILabel()
    private let captureButton = UIButton(type: .system)
    private let cancelButton = UIButton(type: .system)

    // Guía en pantalla (fracción de la vista): banda horizontal en el centro
    private let guideW: CGFloat = 0.84
    private let guideH: CGFloat = 0.22

    private var capturing = false
    private var framesWanted = 20
    private var sumDepth: [Float] = []
    private var countDepth: [Float] = []
    private var depthW = 0, depthH = 0
    private var framesUsed = 0
    private var lastLabelUpdate: TimeInterval = 0

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .black
        sceneView.frame = view.bounds
        sceneView.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        sceneView.session.delegate = self
        view.addSubview(sceneView)

        guide.layer.borderColor = UIColor(red: 1, green: 0.78, blue: 0, alpha: 1).cgColor
        guide.layer.borderWidth = 3
        guide.layer.cornerRadius = 14
        guide.isUserInteractionEnabled = false
        view.addSubview(guide)

        hint.text = "Apunta a la banda de rodadura a 25–35 cm, de frente y con el dibujo en horizontal dentro del marco"
        hint.numberOfLines = 0
        hint.textAlignment = .center
        hint.textColor = .white
        hint.font = .systemFont(ofSize: 16, weight: .semibold)
        hint.backgroundColor = UIColor(white: 0, alpha: 0.55)
        hint.layer.cornerRadius = 12
        hint.clipsToBounds = true
        view.addSubview(hint)

        distanceLabel.textAlignment = .center
        distanceLabel.font = .monospacedDigitSystemFont(ofSize: 22, weight: .bold)
        distanceLabel.textColor = .white
        distanceLabel.text = "— cm"
        view.addSubview(distanceLabel)

        captureButton.setTitle("Medir", for: .normal)
        captureButton.titleLabel?.font = .systemFont(ofSize: 22, weight: .heavy)
        captureButton.backgroundColor = UIColor(red: 1, green: 0.78, blue: 0, alpha: 1)
        captureButton.setTitleColor(.black, for: .normal)
        captureButton.layer.cornerRadius = 18
        captureButton.addTarget(self, action: #selector(startCapture), for: .touchUpInside)
        view.addSubview(captureButton)

        cancelButton.setTitle("Cancelar", for: .normal)
        cancelButton.titleLabel?.font = .systemFont(ofSize: 17, weight: .semibold)
        cancelButton.setTitleColor(.white, for: .normal)
        cancelButton.addTarget(self, action: #selector(cancel), for: .touchUpInside)
        view.addSubview(cancelButton)
    }

    override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        let b = view.bounds, safe = view.safeAreaInsets
        guide.frame = CGRect(x: b.width * (1 - guideW) / 2, y: b.height * (1 - guideH) / 2,
                             width: b.width * guideW, height: b.height * guideH)
        hint.frame = CGRect(x: 20, y: safe.top + 56, width: b.width - 40, height: 74)
        distanceLabel.frame = CGRect(x: 0, y: guide.frame.maxY + 16, width: b.width, height: 30)
        captureButton.frame = CGRect(x: 24, y: b.height - safe.bottom - 84, width: b.width - 48, height: 64)
        cancelButton.frame = CGRect(x: 12, y: safe.top + 8, width: 110, height: 40)
    }

    override func viewWillAppear(_ animated: Bool) {
        super.viewWillAppear(animated)
        let config = ARWorldTrackingConfiguration()
        var sem: ARConfiguration.FrameSemantics = [.sceneDepth]
        if ARWorldTrackingConfiguration.supportsFrameSemantics(.smoothedSceneDepth) { sem.insert(.smoothedSceneDepth) }
        config.frameSemantics = sem
        sceneView.session.run(config)
    }

    override func viewWillDisappear(_ animated: Bool) {
        super.viewWillDisappear(animated)
        sceneView.session.pause()
    }

    @objc private func cancel() { onFinish?(nil) }

    @objc private func startCapture() {
        guard !capturing else { return }
        capturing = true
        sumDepth = []
        countDepth = []
        framesUsed = 0
        captureButton.setTitle("Midiendo… no te muevas", for: .normal)
        captureButton.isEnabled = false
    }

    // MARK: ARSessionDelegate

    func session(_ session: ARSession, didUpdate frame: ARFrame) {
        guard let depthData = frame.smoothedSceneDepth ?? frame.sceneDepth else { return }
        let depth = depthData.depthMap
        let conf = depthData.confidenceMap
        CVPixelBufferLockBaseAddress(depth, .readOnly)
        if let conf = conf { CVPixelBufferLockBaseAddress(conf, .readOnly) }
        defer {
            CVPixelBufferUnlockBaseAddress(depth, .readOnly)
            if let conf = conf { CVPixelBufferUnlockBaseAddress(conf, .readOnly) }
        }
        let w = CVPixelBufferGetWidth(depth), h = CVPixelBufferGetHeight(depth)
        let rowD = CVPixelBufferGetBytesPerRow(depth) / MemoryLayout<Float32>.size
        guard let baseD = CVPixelBufferGetBaseAddress(depth)?.assumingMemoryBound(to: Float32.self) else { return }
        var baseC: UnsafeMutablePointer<UInt8>?
        var rowC = 0
        if let conf = conf {
            baseC = CVPixelBufferGetBaseAddress(conf)?.assumingMemoryBound(to: UInt8.self)
            rowC = CVPixelBufferGetBytesPerRow(conf)
        }

        // Distancia en directo (centro de la imagen)
        if frame.timestamp - lastLabelUpdate > 0.15 {
            lastLabelUpdate = frame.timestamp
            var vals: [Float] = []
            for y in (h / 2 - 4)...(h / 2 + 4) { for x in (w / 2 - 4)...(w / 2 + 4) { vals.append(baseD[y * rowD + x]) } }
            vals.sort()
            let d = vals[vals.count / 2]
            DispatchQueue.main.async {
                self.distanceLabel.text = String(format: "%.0f cm", d * 100)
                self.distanceLabel.textColor = (d > 0.2 && d < 0.4) ? UIColor(red: 0.18, green: 0.9, blue: 0.63, alpha: 1) : .white
            }
        }

        guard capturing else { return }
        if sumDepth.isEmpty {
            depthW = w; depthH = h
            sumDepth = [Float](repeating: 0, count: w * h)
            countDepth = [Float](repeating: 0, count: w * h)
        }
        guard w == depthW, h == depthH else { return }
        for y in 0..<h {
            for x in 0..<w {
                let c: UInt8 = baseC.map { $0[y * rowC + x] } ?? 2
                if c >= 1 {  // confianza media o alta
                    sumDepth[y * w + x] += baseD[y * rowD + x]
                    countDepth[y * w + x] += 1
                }
            }
        }
        framesUsed += 1
        if framesUsed >= framesWanted {
            capturing = false
            let snapshot = frame
            let viewAspect = view.bounds.width / max(1, view.bounds.height)
            DispatchQueue.global(qos: .userInitiated).async {
                let result = self.analyze(frame: snapshot, viewAspect: viewAspect)
                DispatchQueue.main.async { self.onFinish?(result) }
            }
        }
    }

    // MARK: Análisis

    private func analyze(frame: ARFrame, viewAspect: CGFloat) -> [String: Any] {
        let w = depthW, h = depthH
        // Imagen del sensor en horizontal (landscape); el móvil va en vertical: la foto se gira 90° (.right).
        // Vertical (u = 0 izquierda -> 1 derecha, v = 0 arriba -> 1 abajo) <-> sensor: x = v·W, y = (1-u)·H
        let imgRes = frame.camera.imageResolution            // p. ej. 1920 x 1440 (landscape)
        let portraitAspect = imgRes.height / imgRes.width      // ancho/alto de la foto en vertical (0,75)
        let visibleU = min(1, viewAspect / portraitAspect)     // parte del ancho de la foto que se ve en pantalla
        let u0 = 0.5 - Double(guideW * visibleU) / 2, u1 = 0.5 + Double(guideW * visibleU) / 2
        let v0 = 0.5 - Double(guideH) / 2, v1 = 0.5 + Double(guideH) / 2

        let K = frame.camera.intrinsics
        let sx = Float(w) / Float(imgRes.width), sy = Float(h) / Float(imgRes.height)
        let fx = K[0][0] * sx, fy = K[1][1] * sy, cx = K[2][0] * sx, cy = K[2][1] * sy

        // Puntos 3D (mm) de la región de la guía
        var pts: [(x: Double, y: Double, z: Double, u: Double)] = []
        var total = 0
        let xs = Int(v0 * Double(w))..<Int(v1 * Double(w))
        let ys = Int((1 - u1) * Double(h))..<Int((1 - u0) * Double(h))
        for y in ys { for x in xs {
            total += 1
            let n = countDepth[y * w + x]
            guard n >= Float(framesWanted) * 0.5 else { continue }
            let z = Double(sumDepth[y * w + x] / n) * 1000
            guard z > 100, z < 800 else { continue }
            let X = (Double(x) - Double(cx)) * z / Double(fx)
            let Y = (Double(y) - Double(cy)) * z / Double(fy)
            let u = 1 - (Double(y) + 0.5) / Double(h)
            pts.append((X, Y, z, u))
        } }
        let validRatio = total > 0 ? Double(pts.count) / Double(total) : 0
        let image = jpeg(frame: frame)
        guard pts.count > 200 else {
            return ["image": image.b64, "valid_ratio": validRatio, "confidence": "baja", "frames": framesUsed,
                    "error": "El LiDAR no ve bien la banda: acércate a 25–35 cm"]
        }

        // Superficie cuadrática z = a + bX + cY + dX² + eY² + fXY (mínimos cuadrados) -> relieve
        let coef = fitQuadratic(pts.map { ($0.x, $0.y, $0.z) })
        var resid = pts.map { p -> (u: Double, r: Double) in
            let X = p.x, Y = p.y
            let fit = coef[0] + coef[1] * X + coef[2] * Y + coef[3] * X * X + coef[4] * Y * Y + coef[5] * X * Y
            return (p.u, p.z - fit)   // positivo = más lejos = surco
        }
        // Perfil de lado a lado (u): mediana por columna
        let bins = 72
        var cols = [[Double]](repeating: [], count: bins)
        for p in resid {
            let t = (p.u - u0) / (u1 - u0)
            let i = min(bins - 1, max(0, Int(t * Double(bins))))
            cols[i].append(p.r)
        }
        resid.removeAll()
        let profile: [Double?] = cols.map { $0.count >= 3 ? median($0) : nil }

        // Por tercios: tacos = percentil 25, fondo del surco = percentil 95 del perfil
        func zone(_ a: Int, _ b: Int) -> (depth: Double, noise: Double)? {
            let vals = profile[a..<b].compactMap { $0 }
            guard vals.count >= 6 else { return nil }
            let s = vals.sorted()
            let top = s[Int(Double(s.count - 1) * 0.25)], bottom = s[Int(Double(s.count - 1) * 0.95)]
            let ribs = s.filter { $0 <= s[s.count / 2] }
            let mean = ribs.reduce(0, +) / Double(ribs.count)
            let sd = sqrt(ribs.map { ($0 - mean) * ($0 - mean) }.reduce(0, +) / Double(ribs.count))
            return (max(0, bottom - top), sd)
        }
        let third = bins / 3
        let zs = [zone(0, third), zone(third, 2 * third), zone(2 * third, bins)]
        var zones: [String: Any] = [:]
        for (k, z) in zip(["inner", "center", "outer"], zs) { if let z = z { zones[k] = round1(z.depth) } }
        let noise = zs.compactMap { $0?.noise }.max() ?? 9
        let dist = median(pts.map { $0.z })
        let mmPerPx = dist / Double(K[0][0]) / image.scale
        let confidence: String
        if validRatio > 0.8 && noise < 0.6 && dist > 180 && dist < 420 { confidence = "alta" }
        else if validRatio > 0.5 && noise < 1.2 { confidence = "media" }
        else { confidence = "baja" }

        return [
            "image": image.b64,
            "distance_mm": round1(dist),
            "mm_per_px": (mmPerPx * 1000).rounded() / 1000,
            "zones_mm": zones,
            "noise_mm": round1(noise),
            "confidence": confidence,
            "profile_mm": profile.map { v -> Any in v.map { round1($0) as Any } ?? NSNull() },
            "valid_ratio": (validRatio * 100).rounded() / 100,
            "frames": framesUsed,
        ]
    }

    private func jpeg(frame: ARFrame) -> (b64: String, scale: Double) {
        let ci = CIImage(cvPixelBuffer: frame.capturedImage).oriented(.right)
        let maxSide: CGFloat = 2000
        let s = min(1, maxSide / max(ci.extent.width, ci.extent.height))
        let scaled = ci.transformed(by: CGAffineTransform(scaleX: s, y: s))
        let ctx = CIContext()
        guard let cg = ctx.createCGImage(scaled, from: scaled.extent),
              let data = UIImage(cgImage: cg).jpegData(compressionQuality: 0.88) else { return ("", Double(s)) }
        return (data.base64EncodedString(), Double(s))
    }
}

// MARK: - Utilidades

private func round1(_ v: Double) -> Double { (v * 10).rounded() / 10 }

private func median(_ v: [Double]) -> Double {
    let s = v.sorted()
    return s.isEmpty ? 0 : s[s.count / 2]
}

/// Mínimos cuadrados de z = a + bX + cY + dX² + eY² + fXY (ecuaciones normales 6x6, Gauss).
private func fitQuadratic(_ pts: [(Double, Double, Double)]) -> [Double] {
    var A = [[Double]](repeating: [Double](repeating: 0, count: 6), count: 6)
    var B = [Double](repeating: 0, count: 6)
    for (x, y, z) in pts {
        let f = [1, x, y, x * x, y * y, x * y]
        for i in 0..<6 {
            B[i] += f[i] * z
            for j in 0..<6 { A[i][j] += f[i] * f[j] }
        }
    }
    // Eliminación de Gauss con pivote parcial
    for c in 0..<6 {
        var p = c
        for r in (c + 1)..<6 where abs(A[r][c]) > abs(A[p][c]) { p = r }
        A.swapAt(c, p); B.swapAt(c, p)
        guard abs(A[c][c]) > 1e-12 else { continue }
        for r in 0..<6 where r != c {
            let k = A[r][c] / A[c][c]
            for j in c..<6 { A[r][j] -= k * A[c][j] }
            B[r] -= k * B[c]
        }
    }
    return (0..<6).map { abs(A[$0][$0]) > 1e-12 ? B[$0] / A[$0][$0] : 0 }
}
