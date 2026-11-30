import AppKit
import Foundation
import SwiftUI

@MainActor
final class ShelfModel: ObservableObject {
    @Published var status: Status?
    @Published var events: [ShelfEvent] = []
    @Published var inbox: [FileHit] = []
    @Published var results: [FileHit] = []
    @Published var folders: [String] = []
    @Published var query = ""
    @Published var searching = false
    @Published var asked = false
    @Published var updatingIndex = false
    @Published private(set) var searchLimit = 30
    @Published var error = ""
    @Published var online = false

    let service = ServiceSupervisor()
    private var lastEventID = -1
    private var timer: Timer?
    private var searchTask: Task<Void, Never>?
    private var askTask: Task<Void, Never>?

    func start() {
        guard timer == nil else { return }
        service.start()
        Notifier.shared.setup()
        timer = Timer.scheduledTimer(withTimeInterval: 3, repeats: true) { [weak self] _ in
            Task { @MainActor in await self?.poll() }
        }
        Task { await poll() }
    }

    func poll() async {
        do {
            let s = try await API.shared.get("/api/status", as: Status.self)
            status = s
            online = true
            let evs = try await API.shared.get("/api/events?limit=60", as: [ShelfEvent].self)
            let newest = evs.first?.id ?? 0
            if lastEventID >= 0 {
                for e in evs.reversed() where e.id > lastEventID { announce(e) }
            }
            lastEventID = max(lastEventID, newest)
            events = evs
            if s.counts.inbox != inbox.count { await loadInbox() }
        } catch {
            online = false
        }
    }

    private func announce(_ e: ShelfEvent) {
        switch e.kind {
        case "filed", "approved":
            Notifier.shared.post(title: "Filed: \(e.title ?? "")", body: e.message ?? "", path: e.finalPath)
        case "inbox":
            Notifier.shared.post(title: "Needs a decision", body: e.message ?? "", path: e.finalPath)
        default: break
        }
    }

    func loadInbox() async {
        inbox = (try? await API.shared.get("/api/inbox", as: [FileHit].self)) ?? []
    }

    func loadFolders() async {
        folders = (try? await API.shared.get("/api/folders", as: [String].self)) ?? []
    }

    // Instant keyword search while typing.
    func queryChanged() {
        searchLimit = 30
        searchLocally()
    }

    func showMoreResults() {
        searchLimit += 30
        searchLocally()
    }

    private func searchLocally() {
        asked = false
        searchTask?.cancel()
        askTask?.cancel()
        searching = false
        let q = query
        let limit = searchLimit
        guard q.trimmingCharacters(in: .whitespaces).count >= 2 else { results = []; return }
        searchTask = Task {
            try? await Task.sleep(nanoseconds: 180_000_000)
            if Task.isCancelled { return }
            let r = (try? await API.shared.get("/api/search?q=\(API.q(q))&limit=\(limit)", as: [FileHit].self)) ?? []
            if !Task.isCancelled && q == self.query { self.results = r }
        }
    }

    // Ask the AI: understands a question, searches, and ranks the best matches.
    func ask() {
        let q = query.trimmingCharacters(in: .whitespaces)
        guard !q.isEmpty, !searching, status?.index?.descriptions.available != false else { return }
        searchTask?.cancel()
        searching = true
        error = ""
        askTask = Task {
            do {
                let matches = try await API.shared.post("/api/ask", ["q": q], as: [FileHit].self)
                guard !Task.isCancelled else { return }
                results = matches
                asked = true
            } catch {
                guard !Task.isCancelled else { return }
                self.error = error.localizedDescription
            }
            searching = false
        }
    }

    func undo(_ e: ShelfEvent) {
        Task {
            do { _ = try await API.shared.post("/api/undo", ["event_id": e.id], as: OK.self) }
            catch { self.error = error.localizedDescription }
            await poll()
        }
    }

    func approve(_ f: FileHit, folder: String, name: String) {
        Task {
            do {
                _ = try await API.shared.post("/api/approve", ["id": f.id, "folder": folder, "name": name],
                                              as: AnyResult.self)
                await loadInbox()
            } catch { self.error = error.localizedDescription }
            await poll()
        }
    }

    func fileNow() { Task { _ = try? await API.shared.post("/api/file-now", [:], as: OK.self); await poll() } }

    func setPaused(_ p: Bool) {
        Task { _ = try? await API.shared.post("/api/settings", ["paused": p], as: OK.self); await poll() }
    }

    func setGrace(_ m: Double) {
        Task { _ = try? await API.shared.post("/api/settings", ["grace_minutes": m], as: OK.self); await poll() }
    }

    func reindex() { updateIndex("/api/reindex", [:]) }

    func showSavedNote(_ entry: FileNote) {
        if let index = results.firstIndex(where: { $0.id == entry.id }) {
            results[index].user_note = entry.user_note
        }
    }

    func setDescriptions(enabled: Bool, retry: Bool = false) {
        updateIndex("/api/descriptions", ["enabled": enabled, "retry": retry])
    }

    private func updateIndex(_ path: String, _ body: [String: Any]) {
        guard !updatingIndex else { return }
        updatingIndex = true
        error = ""
        Task {
            do { _ = try await API.shared.post(path, body, as: OK.self) }
            catch { self.error = error.localizedDescription }
            await poll()
            updatingIndex = false
        }
    }

    func open(_ path: String) { NSWorkspace.shared.open(URL(fileURLWithPath: path)) }
    func reveal(_ path: String) { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)]) }
    func copy(_ path: String) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(path, forType: .string)
    }
}
