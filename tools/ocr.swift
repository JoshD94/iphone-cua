import Foundation
import Vision
import ImageIO

let args = CommandLine.arguments
let fast = args.contains("--fast")
let server = args.contains("--server")
let paths = args.dropFirst().filter { !$0.hasPrefix("--") }

func run(_ data: Data) -> String {
    guard let src = CGImageSourceCreateWithData(data as CFData, nil),
          let img = CGImageSourceCreateImageAtIndex(src, 0, nil) else { return "{\"error\":\"bad image\"}" }
    let req = VNRecognizeTextRequest()
    req.recognitionLevel = fast ? .fast : .accurate
    req.usesLanguageCorrection = !fast
    try? VNImageRequestHandler(cgImage: img, options: [:]).perform([req])
    var out: [[String: Any]] = []
    for o in req.results ?? [] {
        guard let c = o.topCandidates(1).first else { continue }
        let b = o.boundingBox
        out.append(["t": c.string, "c": Double(c.confidence), "x": Double(b.minX), "y": Double(1 - b.maxY), "w": Double(b.width), "h": Double(b.height)])
    }
    let d = try! JSONSerialization.data(withJSONObject: ["w": img.width, "h": img.height, "items": out])
    return String(data: d, encoding: .utf8)!
}

if server {
    let stdin = FileHandle.standardInput
    let stdout = FileHandle.standardOutput
    while true {
        let hdr = stdin.readData(ofLength: 4)
        if hdr.count < 4 { break }
        let len = hdr.withUnsafeBytes { $0.load(as: UInt32.self).bigEndian }
        if len == 0 { break }
        var buf = Data()
        buf.reserveCapacity(Int(len))
        while buf.count < Int(len) {
            let chunk = stdin.readData(ofLength: Int(len) - buf.count)
            if chunk.isEmpty { break }
            buf.append(chunk)
        }
        if buf.count < Int(len) { break }
        let line = run(buf) + "\n"
        stdout.write(line.data(using: .utf8)!)
    }
} else {
    for p in paths { print(run(try! Data(contentsOf: URL(fileURLWithPath: p)))) }
}
