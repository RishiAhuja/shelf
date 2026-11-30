import AppKit
import SwiftUI

struct RecentView: View {
    @EnvironmentObject private var model: ShelfModel
    let showDetails: (Int) -> Void

    var body: some View {
        VStack(spacing: 0) {
            if let error = model.recentError {
                InlineError(title: "Couldn’t undo filing", message: error).padding(10)
            }
            if let error = model.recentState.error {
                InlineError(title: "Activity unavailable", message: error, retry: reload).padding(10)
            }
            if !model.events.isEmpty {
                List {
                    ForEach(days, id: \.self) { day in
                        Section(dayLabel(day)) {
                            ForEach(activities.filter { Calendar.current.isDate($0.date, inSameDayAs: day) }) { activity in
                                row(activity)
                            }
                        }
                    }
                    if model.events.count >= model.recentLimit {
                        Button("Show older activity", action: model.showMoreRecent)
                            .buttonStyle(.borderless)
                    }
                }
                .listStyle(.plain)
                .scrollContentBackground(.hidden)
            } else if model.recentState == .ready {
                PaneMessage(title: "No activity yet", icon: "clock",
                            message: "Filed downloads and filing decisions appear here.")
            } else if model.recentState.error == nil {
                ProgressView("Loading activity…").controlSize(.small)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                Spacer()
            }
        }
        .task { await model.loadRecent() }
    }

    private func reload() { Task { await model.loadRecent() } }

    private struct Activity: Identifiable {
        let event: ShelfEvent
        let undone: Bool
        let path: String?
        var id: Int { event.id }
        var date: Date { Date(timeIntervalSince1970: event.ts) }
        var reversible: Bool { !undone && (event.can_undo ?? !event.moves.isEmpty) }

        var status: (String, String) {
            if undone { return ("Undone", "arrow.uturn.backward.circle") }
            switch event.kind {
            case "filed": return ("Filed", "checkmark.circle")
            case "approved": return ("Filed from Inbox", "checkmark.circle")
            case "inbox": return ("Sent to Inbox", "tray")
            case "error": return ("Filing error", "exclamationmark.circle")
            default: return (event.kind.capitalized, "clock")
            }
        }
    }

    private var activities: [Activity] {
        let events = model.events
        var reversed = Set(events.compactMap(\.reverses_event_id))
        let legacy = events.filter { $0.undone == 1 }
        for event in events where event.kind == "undone" && event.reverses_event_id == nil {
            guard let fileID = event.file_id else { continue }
            let candidates = legacy.filter { $0.id < event.id && $0.file_id == fileID && !reversed.contains($0.id) }
            let original = candidates.first {
                "Moved back: " + ($0.message ?? "") == event.message
            } ?? candidates.first
            if let original { reversed.insert(original.id) }
        }
        return events.compactMap { event in
            guard !reversed.contains(event.id) else { return nil }
            return Activity(event: event, undone: event.kind == "undone" || event.undone == 1,
                            path: event.undone == 1 ? nil : event.restored_path ?? event.finalPath)
        }
    }

    private var days: [Date] {
        Set(activities.map { Calendar.current.startOfDay(for: $0.date) }).sorted(by: >)
    }

    private func dayLabel(_ day: Date) -> String {
        if Calendar.current.isDateInToday(day) { return "Today" }
        if Calendar.current.isDateInYesterday(day) { return "Yesterday" }
        return day.formatted(date: .abbreviated, time: .omitted)
    }

    private func row(_ activity: Activity) -> some View {
        let event = activity.event
        let title = event.title.flatMap { $0.isEmpty ? nil : $0 }
            ?? activity.path.map { URL(fileURLWithPath: $0).lastPathComponent } ?? activity.status.0
        return HStack(spacing: 9) {
            Image(systemName: activity.status.1).foregroundStyle(.secondary)
                .frame(width: 18).accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 3) {
                if let fileID = event.file_id {
                    Button { showDetails(fileID) } label: {
                        Text(title).font(.callout.weight(.semibold)).lineLimit(1)
                    }
                    .buttonStyle(.plain)
                    .help("Show file details")
                } else {
                    Text(title).font(.callout.weight(.semibold)).lineLimit(1)
                }
                Text(activityLine(activity)).font(.caption).foregroundStyle(.secondary).lineLimit(1)
            }
            Spacer(minLength: 4)
            if activity.reversible {
                if model.undoingEvents.contains(event.id) {
                    ProgressView().controlSize(.small)
                } else {
                    Button("Undo") { model.undo(event) }
                        .buttonStyle(.borderless).controlSize(.small)
                }
            }
        }
        .padding(.vertical, 4)
        .contextMenu {
            if let fileID = event.file_id { Button("Details and context…") { showDetails(fileID) } }
            if let path = activity.path, event.can_undo != false || event.kind == "undone" {
                Button("Show in Finder") { model.reveal(path) }
            }
            if event.kind == "error", let message = event.message {
                Button("Copy error") { model.copy(message) }
            }
        }
    }

    private func activityLine(_ activity: Activity) -> String {
        var pieces = [activity.status.0]
        if ["filed", "approved", "undone"].contains(activity.event.kind), let path = activity.path {
            let folder = URL(fileURLWithPath: path).deletingLastPathComponent().path
            let root = model.downloadsPath
            let destination = folder == root ? "." : folder.hasPrefix(root + "/") ? String(folder.dropFirst(root.count + 1)) : folder
            pieces.append(shortFolder(destination))
        }
        if activity.event.kind == "error", let message = activity.event.message { pieces.append(message) }
        pieces.append(activity.date.formatted(date: .omitted, time: .shortened))
        return pieces.joined(separator: " · ")
    }
}

struct InboxView: View {
    @EnvironmentObject private var model: ShelfModel
    @State private var previewURL: URL?

    var body: some View {
        VStack(spacing: 0) {
            if let error = model.inboxState.error {
                InlineError(title: "Inbox unavailable", message: error, retry: reload).padding(10)
            }
            if !model.inbox.isEmpty {
                List(model.inbox, id: \.uid) { file in
                    InboxRow(file: file) { previewURL = URL(fileURLWithPath: file.path) }
                }
                .listStyle(.plain)
                .scrollContentBackground(.hidden)
            } else if model.inboxState == .ready {
                PaneMessage(title: "You’re caught up", icon: "tray",
                            message: "Downloads that need a filing decision will appear here.")
            } else if model.inboxState.error == nil {
                ProgressView("Loading Inbox…").controlSize(.small)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                Spacer()
            }
        }
        .allowsHitTesting(previewURL == nil)
        .accessibilityHidden(previewURL != nil)
        .shelfQuickLook($previewURL)
        .task { await model.loadInbox() }
    }

    private func reload() { Task { await model.loadInbox() } }
}

private struct InboxRow: View {
    @EnvironmentObject private var model: ShelfModel
    let file: FileHit
    let quickLook: () -> Void
    @State private var customizing = false
    @State private var folder = ""
    @State private var name = ""

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Image(nsImage: NSWorkspace.shared.icon(forFile: file.path))
                .resizable().scaledToFit().frame(width: 28, height: 28)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 7) {
                Text(file.title.flatMap { $0.isEmpty ? nil : $0 } ?? file.name)
                    .font(.callout.weight(.semibold)).lineLimit(2)
                if let reason = file.reason, !reason.isEmpty {
                    Text(reason).font(.caption).foregroundStyle(.secondary)
                }
                if let suggested = file.suggested_folder, !suggested.isEmpty {
                    Label("Suggested folder · \(shortFolder(suggested))", systemImage: "folder")
                        .font(.caption).foregroundStyle(.secondary).help(suggested)
                }
                HStack(spacing: 8) {
                    if let suggested = file.suggested_folder, !suggested.isEmpty, !customizing {
                        Button("File here") {
                            model.approve(file, folder: suggested, name: file.suggested_name ?? file.name)
                        }
                        .buttonStyle(.borderedProminent)
                    }
                    Button(customizing ? "Cancel" : "Choose folder…") {
                        if !customizing {
                            folder = file.suggested_folder ?? ""
                            name = file.suggested_name ?? file.name
                            if model.foldersState != .ready { loadFolders() }
                        }
                        customizing.toggle()
                    }
                    .buttonStyle(.borderless)
                    Button("Quick Look", action: quickLook).buttonStyle(.borderless)
                    if model.filingItems.contains(file.id) { ProgressView().controlSize(.small) }
                }
                .controlSize(.small)
                if customizing { folderEditor }
                if let error = model.inboxErrors[file.id] {
                    InlineError(title: "Couldn’t file \(file.name)", message: error)
                }
            }
        }
        .padding(.vertical, 7)
        .frame(maxWidth: .infinity, alignment: .leading)
        .disabled(model.filingItems.contains(file.id))
        .contextMenu {
            Button("Open") { model.open(file.path) }
            Button("Quick Look", action: quickLook)
            Button("Show in Finder") { model.reveal(file.path) }
        }
    }

    private var folderEditor: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                TextField("Folder in Downloads", text: $folder)
                    .accessibilityLabel("Folder in Downloads")
                Menu("Browse folders") {
                    ForEach(folderChoices, id: \.self) { path in Button(path) { folder = path } }
                }
                .fixedSize()
                .disabled(folderChoices.isEmpty)
            }
            TextField("File name", text: $name).accessibilityLabel("File name")
            if let error = model.foldersState.error {
                InlineError(title: "Couldn’t load folders", message: error, retry: loadFolders)
            }
            Button("File in this folder") {
                model.approve(file, folder: folder.trimmingCharacters(in: .whitespacesAndNewlines),
                              name: name.trimmingCharacters(in: .whitespacesAndNewlines))
            }
            .buttonStyle(.borderedProminent)
            .disabled(folder.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                      || name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
        }
        .textFieldStyle(.roundedBorder)
        .controlSize(.small)
    }

    private var folderChoices: [String] {
        let term = folder.trimmingCharacters(in: .whitespacesAndNewlines)
        let matches = model.folders.filter { $0.localizedCaseInsensitiveContains(term) }
        return Array((term.isEmpty || matches.isEmpty ? model.folders : matches).prefix(40))
    }

    private func loadFolders() { Task { await model.loadFolders() } }
}
