import AppKit
import Foundation
import SwiftUI

enum LoadState: Equatable {
    case idle, loading, ready, failed(String)

    var error: String? {
        if case .failed(let message) = self { return message }
        return nil
    }
}

enum ConnectionState {
    case connecting, ready, offline
}

@MainActor
final class ShelfModel: ObservableObject {
    @Published var status: Status?
    @Published var events: [ShelfEvent] = []
    @Published var inbox: [FileHit] = []
    @Published var results: [FileHit] = []
    @Published var folders: [String] = []
    @Published var extractionIssues: [FileHit] = []
    @Published var query = "" {
        didSet {
            if query != oldValue {
                searchLimit = 30
                searchLocally(debounce: true)
            }
        }
    }
    @Published var filters: SearchFilters?
    @Published var searchState: LoadState = .idle
    @Published var inboxState: LoadState = .idle
    @Published var recentState: LoadState = .idle
    @Published var foldersState: LoadState = .idle
    @Published var extractionState: LoadState = .idle
    @Published var connection: ConnectionState = .connecting
    @Published var searching = false
    @Published var asked = false
    @Published var updatingIndex = false
    @Published var statusError: String?
    @Published var recentError: String?
    @Published var inboxErrors: [Int: String] = [:]
    @Published var filingItems: Set<Int> = []
    @Published var undoingEvents: Set<Int> = []
    @Published private(set) var searchLimit = 30
    @Published private(set) var recentLimit = 60

    let service = ServiceSupervisor()
    private var lastEventID = -1
    private var timer: Timer?
    private var searchTask: Task<Void, Never>?
    private var askTask: Task<Void, Never>?
    private var lastSearchUsedAI = false
    private var polling = false
    private var loadingRecent = false
    private var inboxRequest = 0
    private var noteDrafts: [Int: String] = [:]
    private var visibleWindows: Set<UUID> = []

    init(initialQuery: String = "") {
        query = initialQuery
    }

    var online: Bool { connection == .ready }
    var downloadsPath: String {
        status?.root ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Downloads").path
    }

    func start() {
        guard timer == nil else { return }
        service.start()
        Notifier.shared.setup()
        timer = Timer.scheduledTimer(withTimeInterval: 3, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let self else { return }
                await self.poll(activityOnly: self.visibleWindows.isEmpty)
            }
        }
        Task { await poll() }
    }

    func windowAppeared(_ id: UUID) {
        guard visibleWindows.insert(id).inserted, timer != nil else { return }
        Task { await poll() }
    }

    func windowDisappeared(_ id: UUID) {
        visibleWindows.remove(id)
    }

    func poll(activityOnly: Bool = false) async {
        guard !polling else { return }
        polling = true
        defer { polling = false }
        if activityOnly, connection == .ready, lastEventID >= 0, recentState == .ready,
           let activity = try? await API.shared.get("/api/activity", as: Activity.self),
           activity.last_event_id == lastEventID, visibleWindows.isEmpty {
            return
        }
        do {
            let previousInboxCount = status?.counts.inbox
            let current = try await API.shared.get("/api/status", as: Status.self)
            if status != current { status = current }
            if connection != .ready { connection = .ready }
            if current.counts.inbox != previousInboxCount || inboxState.error != nil
                || (inboxState == .idle && current.counts.inbox > 0) {
                await loadInbox()
            }
        } catch {
            if connection != .offline { connection = .offline }
            return
        }
        await loadRecent()
    }

    func loadRecent() async {
        guard !loadingRecent else { return }
        loadingRecent = true
        defer { loadingRecent = false }
        if events.isEmpty && recentState == .idle { recentState = .loading }
        do {
            let incoming = try await API.shared.get("/api/events?limit=\(recentLimit)", as: [ShelfEvent].self)
            let newest = incoming.first?.id ?? 0
            if lastEventID >= 0 {
                for event in incoming.reversed() where event.id > lastEventID { announce(event) }
            }
            lastEventID = max(lastEventID, newest)
            if events != incoming { events = incoming }
            if recentState != .ready { recentState = .ready }
        } catch {
            recentState = .failed(error.localizedDescription)
        }
    }

    func showMoreRecent() {
        recentLimit += 60
        Task { await loadRecent() }
    }

    private func announce(_ event: ShelfEvent) {
        switch event.kind {
        case "filed", "approved":
            Notifier.shared.post(title: "Filed: \(event.title ?? "")", body: event.message ?? "", path: event.finalPath)
        case "inbox":
            Notifier.shared.post(title: "Needs a decision", body: event.message ?? "", path: event.finalPath)
        default: break
        }
    }

    func loadInbox(refresh: Bool = false) async {
        guard refresh || inboxState != .loading else { return }
        inboxRequest += 1
        let request = inboxRequest
        inboxState = .loading
        do {
            let incoming = try await API.shared.get("/api/inbox", as: [FileHit].self)
            guard request == inboxRequest else { return }
            inbox = incoming
            inboxState = .ready
        } catch {
            guard request == inboxRequest else { return }
            inboxState = Task.isCancelled ? .idle : .failed(error.localizedDescription)
        }
    }

    func loadFolders() async {
        guard foldersState != .loading else { return }
        foldersState = .loading
        do {
            folders = try await API.shared.get("/api/folders", as: [String].self)
            foldersState = .ready
        } catch {
            foldersState = .failed(error.localizedDescription)
        }
    }

    func loadExtractionIssues() async {
        guard extractionState != .loading else { return }
        extractionState = .loading
        do {
            extractionIssues = try await API.shared.get("/api/extraction-issues", as: [FileHit].self)
            extractionState = .ready
        } catch {
            extractionState = .failed(error.localizedDescription)
        }
    }

    func showMoreResults() {
        searchLimit += 30
        searchLocally()
    }

    func retrySearch() {
        if lastSearchUsedAI { ask() } else { searchLocally() }
    }

    func submitLocalSearch() { searchLocally() }

    private func searchLocally(debounce: Bool = false) {
        asked = false
        lastSearchUsedAI = false
        searchTask?.cancel()
        askTask?.cancel()
        searching = false
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines)
        let limit = searchLimit
        guard q.count >= 2 else {
            results = []
            filters = nil
            searchState = .idle
            return
        }
        if debounce {
            filters = nil
            results = []
        }
        searchState = .loading
        searchTask = Task {
            do {
                if debounce { try await Task.sleep(nanoseconds: 180_000_000) }
                let response = try await API.shared.get("/api/search?q=\(API.q(q))&limit=\(limit)&details=1", as: SearchResponse.self)
                try Task.checkCancellation()
                results = response.results
                filters = response.filters
                searchState = .ready
            } catch {
                guard !Task.isCancelled else { return }
                searchState = .failed(error.localizedDescription)
            }
        }
    }

    func ask() {
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty, !searching, online, status?.index?.descriptions.available != false else { return }
        searchTask?.cancel()
        searching = true
        lastSearchUsedAI = true
        searchState = .loading
        askTask = Task {
            do {
                let response = try await API.shared.post("/api/ask", ["q": q, "details": true], as: SearchResponse.self)
                try Task.checkCancellation()
                results = response.results
                filters = response.filters
                asked = true
                searchState = .ready
            } catch {
                guard !Task.isCancelled else { return }
                searchState = .failed(error.localizedDescription)
            }
            searching = false
        }
    }

    func undo(_ event: ShelfEvent) {
        guard undoingEvents.insert(event.id).inserted else { return }
        recentError = nil
        Task {
            defer { undoingEvents.remove(event.id) }
            do {
                _ = try await API.shared.post("/api/undo", ["event_id": event.id], as: OK.self)
                await poll()
            } catch { recentError = error.localizedDescription }
        }
    }

    func approve(_ file: FileHit, folder: String, name: String) {
        guard filingItems.insert(file.id).inserted else { return }
        inboxErrors.removeValue(forKey: file.id)
        Task {
            defer { filingItems.remove(file.id) }
            do {
                _ = try await API.shared.post("/api/approve", ["id": file.id, "folder": folder, "name": name], as: AnyResult.self)
                inbox.removeAll { $0.id == file.id }
                await loadInbox(refresh: true)
                await poll()
            } catch { inboxErrors[file.id] = error.localizedDescription }
        }
    }

    func fileNow() { updateStatus("/api/file-now", [:]) }
    func setPaused(_ paused: Bool) { updateStatus("/api/settings", ["paused": paused]) }
    func setGrace(_ minutes: Double) { updateStatus("/api/settings", ["grace_minutes": minutes]) }
    func reindex() { updateStatus("/api/reindex", [:]) }

    func setDescriptions(enabled: Bool, retry: Bool = false) {
        updateStatus("/api/descriptions", ["enabled": enabled, "retry": retry])
    }

    private func updateStatus(_ path: String, _ body: [String: Any]) {
        guard !updatingIndex else { return }
        updatingIndex = true
        statusError = nil
        Task {
            defer { updatingIndex = false }
            do {
                _ = try await API.shared.post(path, body, as: OK.self)
                let refreshed = try await API.shared.get("/api/status", as: Status.self)
                status = refreshed
                connection = .ready
            } catch { statusError = error.localizedDescription }
        }
    }

    func noteDraft(for id: Int) -> String? { noteDrafts[id] }

    func updateNoteDraft(_ note: String, for entry: FileNote) {
        noteDrafts[entry.id] = note == entry.user_note ? nil : note
    }

    func showSavedNote(_ entry: FileNote) {
        noteDrafts.removeValue(forKey: entry.id)
        if let index = results.firstIndex(where: { $0.id == entry.id }) {
            results[index].user_note = entry.user_note
        }
    }

    func open(_ path: String) { NSWorkspace.shared.open(URL(fileURLWithPath: path)) }
    func reveal(_ path: String) { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)]) }
    func copy(_ path: String) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(path, forType: .string)
    }
}
