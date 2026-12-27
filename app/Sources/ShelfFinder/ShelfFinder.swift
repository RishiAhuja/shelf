import Cocoa
import FinderSync

/// Shows in Finder which files are backed up. It asks the Shelf service on this Mac and never opens the files.
@objc(ShelfFinder)
final class ShelfFinder: FIFinderSync {
    private enum State: String, CaseIterable {
        case done, waiting, kept, failed

        var label: String {
            switch self {
            case .done: "Backed up to Keeps"
            case .waiting: "Waiting to back up"
            case .kept: "Kept on this Mac"
            case .failed: "Couldn’t back up"
            }
        }

        var image: NSImage {
            let (symbol, color): (String, NSColor) = switch self {
            case .done: ("checkmark.circle.fill", .systemGreen)
            case .waiting: ("arrow.up.circle.fill", .systemBlue)
            case .kept: ("lock.circle.fill", .systemGray)
            case .failed: ("exclamationmark.circle.fill", .systemRed)
            }
            let style = NSImage.SymbolConfiguration(pointSize: 256, weight: .semibold)
                .applying(.init(paletteColors: [.white, color]))
            return NSImage(size: NSSize(width: 320, height: 320), flipped: false) { rect in
                NSImage(systemSymbolName: symbol, accessibilityDescription: nil)?.withSymbolConfiguration(style)?
                    .draw(in: rect)
                return true
            }
        }
    }

    private struct Folder: Decodable { let states: [String: String] }
    private struct Watched: Decodable { let folders: [String] }
    private struct Link: Decodable { let url: URL }

    private let finder = FIFinderSyncController.default()
    private var states: [String: [String: State]] = [:]
    private var shown: [String: [String: URL]] = [:]
    private var loading: Set<String> = []
    private var timer: Timer?

    override init() {
        super.init()
        for state in State.allCases {
            finder.setBadgeImage(state.image, label: state.label, forBadgeIdentifier: state.rawValue)
        }
        finder.directoryURLs = []
        timer = Timer.scheduledTimer(withTimeInterval: 5, repeats: true) { [weak self] _ in self?.refresh() }
        refresh()
    }

    // MARK: Badges

    override func requestBadgeIdentifier(for url: URL) {
        let folder = url.deletingLastPathComponent().path
        shown[folder, default: [:]][url.lastPathComponent] = url
        if let known = states[folder] {
            finder.setBadgeIdentifier(known[url.lastPathComponent]?.rawValue ?? "", for: url)
        } else {
            load(folder)
        }
    }

    override func endObservingDirectory(at url: URL) {
        shown[url.path] = nil
        states[url.path] = nil
    }

    private func refresh() {
        Service.get("/api/backup/watched", as: Watched.self) { [weak self] watched in
            guard let self else { return }
            // No answer means Shelf isn’t running. A stale tick would be worse than none.
            let folders = Set((watched?.folders ?? []).map { URL(fileURLWithPath: $0, isDirectory: true) })
            if finder.directoryURLs != folders { finder.directoryURLs = folders }
            if folders.isEmpty {
                for folder in shown.keys { apply([:], to: folder) }
            } else {
                shown.keys.forEach(load)
            }
        }
    }

    private func load(_ folder: String) {
        guard loading.insert(folder).inserted else { return }
        Service.get("/api/backup/folder?path=\(Service.encoded(folder))", as: Folder.self) { [weak self] answer in
            guard let self else { return }
            loading.remove(folder)
            apply((answer?.states ?? [:]).compactMapValues(State.init), to: folder)
        }
    }

    private func apply(_ new: [String: State], to folder: String) {
        guard let items = shown[folder] else { return }
        let old = states[folder]
        states[folder] = new
        for (name, url) in items where old == nil || old?[name] != new[name] {
            finder.setBadgeIdentifier(new[name]?.rawValue ?? "", for: url)
        }
    }

    // MARK: Menu

    override func menu(for kind: FIMenuKind) -> NSMenu? {
        guard kind == .contextualMenuForItems, let items = finder.selectedItemURLs(), !items.isEmpty else { return nil }
        let selected = items.map { states[$0.deletingLastPathComponent().path]?[$0.lastPathComponent] }
        let menu = NSMenu()
        func add(_ title: String, _ action: Selector, _ symbol: String) {
            let item = menu.addItem(withTitle: title, action: action, keyEquivalent: "")
            item.image = NSImage(systemSymbolName: symbol, accessibilityDescription: nil)
        }
        if selected.contains(where: { $0 != .done }) {
            // One private file can be sent on purpose. Among several, private files stay here.
            let anyway = items.count == 1 && selected[0] == .kept && !items[0].hasDirectoryPath
            add(anyway ? "Back Up to Keeps Anyway" : "Back Up to Keeps Now", #selector(backUp), "arrow.up.circle")
        }
        if selected.contains(where: { $0 != .kept }) {
            add("Keep on This Mac", #selector(keep), "lock")
        }
        if items.count == 1, selected[0] == .done {
            add("Open in Keeps", #selector(openInKeeps), "safari")
        }
        return menu.items.isEmpty ? nil : menu
    }

    @objc private func backUp() { choose("back_up") }
    @objc private func keep() { choose("keep") }

    private func choose(_ choice: String) {
        guard let paths = finder.selectedItemURLs()?.map(\.path), !paths.isEmpty else { return }
        Service.post("/api/backup/choose", ["paths": paths, "choice": choice], as: Empty.self) { [weak self] _ in
            self?.refresh()
        }
    }

    @objc private func openInKeeps() {
        guard let path = finder.selectedItemURLs()?.first?.path else { return }
        Service.post("/api/backup/link", ["path": path], as: Link.self) { link in
            guard let url = link?.url, url.scheme == "https" || url.scheme == "http" else { return }
            NSWorkspace.shared.open(url)
        }
    }
}

private struct Empty: Decodable {}

/// The Shelf service on this Mac. The token is a file that only this user can read.
private enum Service {
    private static let session = URLSession(configuration: .ephemeral)
    private static let token: URL = {
        // Inside the sandbox, the usual home directory is the extension’s own container.
        let home = getpwuid(getuid()).flatMap { String(validatingCString: $0.pointee.pw_dir) } ?? NSHomeDirectory()
        return URL(fileURLWithPath: home).appendingPathComponent("Library/Application Support/Shelf/token")
    }()

    static func encoded(_ text: String) -> String {
        text.addingPercentEncoding(withAllowedCharacters: .alphanumerics) ?? ""
    }

    static func get<T: Decodable>(_ path: String, as type: T.Type, done: @escaping (T?) -> Void) {
        send(path, body: nil, as: type, done: done)
    }

    static func post<T: Decodable>(_ path: String, _ body: [String: Any], as type: T.Type, done: @escaping (T?) -> Void) {
        send(path, body: body, as: type, done: done)
    }

    private static func send<T: Decodable>(_ path: String, body: [String: Any]?, as type: T.Type,
                                           done: @escaping (T?) -> Void) {
        var request = URLRequest(url: URL(string: "http://127.0.0.1:47321\(path)")!)
        request.timeoutInterval = 10
        let secret = (try? String(contentsOf: token, encoding: .utf8)) ?? ""
        request.setValue(secret.trimmingCharacters(in: .whitespacesAndNewlines), forHTTPHeaderField: "X-Shelf-Token")
        if let body {
            request.httpMethod = "POST"
            request.httpBody = try? JSONSerialization.data(withJSONObject: body)
        }
        session.dataTask(with: request) { data, response, _ in
            let answer = (response as? HTTPURLResponse)?.statusCode == 200
                ? data.flatMap { try? JSONDecoder().decode(T.self, from: $0) } : nil
            DispatchQueue.main.async { done(answer) }
        }.resume()
    }
}
