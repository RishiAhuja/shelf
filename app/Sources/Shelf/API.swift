import Foundation

struct FileHit: Codable, Identifiable, Hashable {
    let id: Int
    let path: String
    let name: String
    let folder: String
    let title: String?
    let summary: String?
    let tags: String?
    let kind: String?
    let mtime: Double?
    let exists: Bool?
    let why: String?
    let match_detail: String?
    let excerpt: String?
    let country: String?
    let captured_at: String?
    let visual_caption: String?
    var user_note: String?
    // inbox extras
    let suggested_folder: String?
    let suggested_name: String?
    let reason: String?
    let confidence: Double?

    var uid: String { "\(id)-\(path)" }
}

struct FileNote: Codable {
    let id: Int
    let name: String
    let path: String
    let folder: String
    let origin_name: String?
    let title: String?
    let summary: String?
    let tags: String?
    let country: String?
    let captured_at: String?
    let user_note: String
    let note_revision: Int
    let local_only: Bool
    let keep_on_mac: Bool
    let described_by_claude: Bool
}

struct ShelfEvent: Codable, Identifiable, Hashable {
    let id: Int
    let ts: Double
    let kind: String
    let file_id: Int?
    let title: String?
    let message: String?
    let moves: [[String]]
    let undone: Int

    /// Where the file ended up (last move's destination).
    var finalPath: String? { moves.last?.last }
}

struct Pending: Codable, Hashable { let name: String; let seconds_left: Int }
struct Usage: Codable, Hashable { let calls: Int; let input_tokens: Int; let output_tokens: Int; let cost_usd: Double }
struct Counts: Codable, Hashable { let indexed: Int; let inbox: Int; let summarized: Int }

struct IndexStatus: Codable {
    struct Visuals: Codable {
        let available: Bool
        let remaining: Int
        let completed: Int
        let failed: Int

        var total: Int { remaining + completed + failed }
    }
    struct Scan: Codable {
        let state: String
        let checked: Int
        let total: Int
        let error: String

        var active: Bool { state == "waiting" || state == "scanning" }
    }

    struct Descriptions: Codable {
        let available: Bool
        let enabled: Bool
        let running: Bool
        let retrying: Bool
        let remaining: Int
        let completed: Int
        let failed: Int
        let waiting: Int?
        let metadata_only: Int?
        let kept_local: Int?

        var total: Int { remaining + completed + failed }
    }

    let scan: Scan
    let descriptions: Descriptions
    let visuals: Visuals?
}

struct Status: Codable {
    let version: String
    let paused: Bool
    let grace_minutes: Double
    let threshold: Double
    let pending: [Pending]
    let processing: String
    let last_error: String
    let counts: Counts
    let usage_24h: Usage
    let usage_total: Usage
    let index: IndexStatus?
}

enum APIError: LocalizedError {
    case server(String)
    var errorDescription: String? { if case .server(let m) = self { return m }; return nil }
}

/// Talks to the local Shelf service on 127.0.0.1, authenticated with a token only this user can read.
final class API {
    static let shared = API()
    let port = 47321
    private let session: URLSession = {
        let c = URLSessionConfiguration.ephemeral
        c.timeoutIntervalForRequest = 90
        return URLSession(configuration: c)
    }()

    private var token: String {
        let url = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/Shelf/token")
        return (try? String(contentsOf: url, encoding: .utf8))?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    }

    private func request(_ path: String, method: String = "GET", body: [String: Any]? = nil) -> URLRequest {
        var r = URLRequest(url: URL(string: "http://127.0.0.1:\(port)\(path)")!)
        r.httpMethod = method
        r.setValue(token, forHTTPHeaderField: "X-Shelf-Token")
        if let body {
            r.httpBody = try? JSONSerialization.data(withJSONObject: body)
            r.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        return r
    }

    func get<T: Decodable>(_ path: String, as: T.Type) async throws -> T {
        let (data, resp) = try await session.data(for: request(path))
        return try decode(data, resp)
    }

    func post<T: Decodable>(_ path: String, _ body: [String: Any], as: T.Type) async throws -> T {
        let (data, resp) = try await session.data(for: request(path, method: "POST", body: body))
        return try decode(data, resp)
    }

    private func decode<T: Decodable>(_ data: Data, _ resp: URLResponse) throws -> T {
        if let h = resp as? HTTPURLResponse, h.statusCode >= 400 {
            let msg = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["error"] as? String
            throw APIError.server(msg ?? "HTTP \(h.statusCode)")
        }
        return try JSONDecoder().decode(T.self, from: data)
    }

    static func q(_ s: String) -> String {
        s.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed.subtracting(CharacterSet(charactersIn: "&+="))) ?? s
    }
}

struct OK: Codable { let ok: Bool? }
struct AnyResult: Codable { let ok: Bool?; let message: String?; let path: String? }
