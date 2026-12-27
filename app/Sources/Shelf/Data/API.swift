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
    let described_by_ai: Bool
    let backup: FileBackup?
}

struct FileBackup: Codable, Equatable {
    let state: String
    let backed_up_at: Double?
    let in_keeps: Bool?
    let reason: String?
}

struct BackupStatus: Codable, Equatable {
    struct Total: Codable, Equatable { let files: Int; let bytes: Int64 }
    struct Totals: Codable, Equatable { let done: Total; let waiting: Total; let kept: Total; let failed: Total }
    struct Location: Codable, Equatable, Identifiable {
        let name: String
        let path: String
        let enabled: Bool
        var id: String { name }
    }

    let connected: Bool
    let enabled: Bool
    let host: String
    let name: String
    let phase: String
    let problem: String
    let current: String
    let last_backup_at: Double?
    let totals: Totals
    let locations: [Location]

    var summary: String {
        switch phase {
        case "off": "Off"
        case "paused": "Paused"
        case "problem": "Needs attention"
        case "scanning": "Checking files"
        case "working": "\(totals.waiting.files.formatted()) waiting"
        default: "Up to date"
        }
    }
}

struct BackupItem: Codable, Identifiable {
    let path: String
    let reason: String
    let size: Int64
    var id: String { path }
    var name: String { (path as NSString).lastPathComponent }
    var folder: String {
        let folder = (path as NSString).deletingLastPathComponent
        let home = FileManager.default.homeDirectoryForCurrentUser.path + "/"
        return folder.hasPrefix(home) ? String(folder.dropFirst(home.count)) : folder
    }
}

struct BackupLink: Codable { let url: URL }

struct ShelfEvent: Codable, Identifiable, Hashable {
    let id: Int
    let ts: Double
    let kind: String
    let file_id: Int?
    let title: String?
    let message: String?
    let moves: [[String]]
    let undone: Int
    let reverses_event_id: Int?
    let restored_path: String?
    let can_undo: Bool?

    /// Where the file ended up (last move's destination).
    var finalPath: String? { moves.last?.last }
}

struct SearchFilters: Codable {
    let kind: String
    let `extension`: String
    let country: String
    let start_date: String
    let end_date: String

    var labels: [String] {
        let typeNames = ["image": "Photos", "video": "Videos", "document": "Documents"]
        let type = `extension`.isEmpty ? (typeNames[kind] ?? kind.capitalized) : `extension`.uppercased()
        return [type, country, dateLabel].filter { !$0.isEmpty }
    }

    private var dateLabel: String {
        guard !start_date.isEmpty else { return "" }
        let iso = DateFormatter()
        iso.locale = Locale(identifier: "en_US_POSIX")
        iso.timeZone = TimeZone(secondsFromGMT: 0)
        iso.dateFormat = "yyyy-MM-dd"
        guard let start = iso.date(from: start_date), let end = iso.date(from: end_date) else { return start_date }
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = iso.timeZone
        let days = calendar.dateComponents([.day], from: start, to: end).day
        let display = DateFormatter()
        display.timeZone = iso.timeZone
        if start_date.hasSuffix("-01-01"), days == 365 || days == 366 {
            return String(start_date.prefix(4))
        }
        if start_date.hasSuffix("-01"), calendar.date(byAdding: .month, value: 1, to: start) == end {
            display.setLocalizedDateFormatFromTemplate("yMMM")
            return display.string(from: start)
        }
        display.dateStyle = .medium
        if days == 1 { return display.string(from: start) }
        let range = DateIntervalFormatter()
        range.dateStyle = .medium
        range.timeStyle = .none
        range.timeZone = iso.timeZone
        return range.string(from: start, to: end.addingTimeInterval(-86400))
    }
}

struct SearchResponse: Codable {
    let results: [FileHit]
    let filters: SearchFilters
}

struct Pending: Codable, Hashable { let name: String; let seconds_left: Int }
struct Usage: Codable, Hashable {
    let calls: Int
    let input_tokens: Int
    let output_tokens: Int
    let cost_usd: Double
    let unpriced_calls: Int?
}
struct Counts: Codable, Hashable { let indexed: Int; let inbox: Int; let summarized: Int }

struct IndexStatus: Codable, Equatable {
    struct Visuals: Codable, Equatable {
        let available: Bool
        let remaining: Int
        let completed: Int
        let failed: Int

        var total: Int { remaining + completed + failed }
    }
    struct Scan: Codable, Equatable {
        let state: String
        let checked: Int
        let total: Int
        let error: String

        var active: Bool { state == "waiting" || state == "scanning" }
    }

    struct Descriptions: Codable, Equatable {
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

struct Status: Codable, Equatable {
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
    let root: String?
    let index: IndexStatus?
    let backup: BackupStatus?
}

struct Activity: Decodable {
    let last_event_id: Int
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
        switch path {
        case "/api/ask", "/api/ai/benchmark": r.timeoutInterval = 170
        case "/api/ai/check", "/api/backup/connect": r.timeoutInterval = 60
        case "/api/ai", "/api/ai/disconnect": r.timeoutInterval = 65
        default: r.timeoutInterval = 12
        }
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
