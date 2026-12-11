import ActivityKit
import CryptoKit
import Foundation

struct GateRequest: Codable, Identifiable, Hashable {
    let id: String
    let agent: String
    let reason: String
    let minutes: Int
    let at: Double
    let status: String
    let exp: Double?
    let tok: String?
    let start: Double?
    let end: Double?
}

struct GateSession: Codable, Hashable {
    let rid: String
    let agent: String
    let reason: String
    let until: Double
    let started: Double
}

struct GateState: Codable {
    let mode: String
    let session: GateSession?
    let requests: [GateRequest]
    let now: Double
}

struct AgentActivityAttributes: ActivityAttributes {
    struct ContentState: Codable, Hashable {
        var agent: String
        var reason: String
        var until: Date
    }
    var title: String
}

enum GateError: LocalizedError {
    case notConfigured
    case server(String)
    var errorDescription: String? {
        switch self {
        case .notConfigured: return "The app has no daemon key. Rebuild it from the Mac."
        case .server(let s): return s
        }
    }
}

struct Gate {
    static let shared = Gate()

    let key: SymmetricKey?
    let base: URL?

    init() {
        let info = Bundle.main.infoDictionary ?? [:]
        let hex = (info["GateKey"] as? String) ?? ""
        let url = (info["GateURL"] as? String) ?? ""
        var bytes = [UInt8]()
        var idx = hex.startIndex
        while idx < hex.endIndex, let next = hex.index(idx, offsetBy: 2, limitedBy: hex.endIndex) {
            if let b = UInt8(hex[idx..<next], radix: 16) { bytes.append(b) }
            idx = next
        }
        key = bytes.count >= 16 ? SymmetricKey(data: Data(bytes)) : nil
        base = URL(string: url)
    }

    func call(_ method: String, _ path: String, body: [String: Any]? = nil) async throws -> Data {
        guard let key, let base, let url = URL(string: path, relativeTo: base) else { throw GateError.notConfigured }
        var req = URLRequest(url: url, timeoutInterval: 8)
        req.httpMethod = method
        let data = try body.map { try JSONSerialization.data(withJSONObject: $0) } ?? Data()
        if method != "GET" {
            req.httpBody = data
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        let ts = String(Int(Date().timeIntervalSince1970))
        let nonce = UUID().uuidString
        let digest = SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
        let msg = "\(method)\n\(url.path)\n\(ts)\n\(nonce)\n\(digest)"
        let mac = HMAC<SHA256>.authenticationCode(for: Data(msg.utf8), using: key)
        req.setValue(ts, forHTTPHeaderField: "X-Gate-TS")
        req.setValue(nonce, forHTTPHeaderField: "X-Gate-Nonce")
        req.setValue(mac.map { String(format: "%02x", $0) }.joined(), forHTTPHeaderField: "X-Gate-Sig")
        let (out, resp) = try await URLSession.shared.data(for: req)
        if let http = resp as? HTTPURLResponse, http.statusCode >= 300 {
            let msg = (try? JSONSerialization.jsonObject(with: out) as? [String: Any])?["error"] as? String
            throw GateError.server(msg ?? "HTTP \(http.statusCode)")
        }
        return out
    }

    func state() async throws -> GateState {
        try JSONDecoder().decode(GateState.self, from: try await call("GET", "/app/state"))
    }

    func decide(_ rid: String, _ decision: String, minutes: Int? = nil, start: Date? = nil, tok: String? = nil, exp: Double? = nil) async throws {
        var b: [String: Any] = ["rid": rid, "decision": decision]
        if let minutes { b["minutes"] = minutes }
        if let start { b["start"] = start.timeIntervalSince1970 }
        if let tok { b["tok"] = tok }
        if let exp { b["exp"] = exp }
        _ = try await call("POST", "/app/decide", body: b)
    }

    func stop() async throws {
        _ = try await call("POST", "/app/stop", body: [:])
    }

    func allowNow(minutes: Int = 30) async throws {
        _ = try await call("POST", "/app/allow_now", body: ["minutes": minutes])
    }

    func setMode(_ mode: String) async throws {
        _ = try await call("POST", "/app/mode", body: ["mode": mode])
    }

    func register(_ fields: [String: String]) async throws {
        _ = try await call("POST", "/app/register", body: fields)
    }
}
