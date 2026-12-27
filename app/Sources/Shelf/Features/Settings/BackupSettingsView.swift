import FinderSync
import SwiftUI

struct BackupSettingsView: View {
    @EnvironmentObject private var model: ShelfModel
    @State private var code = ""
    @State private var folders: Set<String> = []
    @State private var busy = false
    @State private var error: String?
    @State private var finderEnabled = FIFinderSyncController.isExtensionEnabled
    @State private var confirmDisconnect = false
    @State private var list: BackupList?

    init(list: BackupList? = nil) { _list = State(initialValue: list) }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 13) {
                if let error { InlineError(title: "Couldn’t update backup", message: error) }
                if let backup = model.status?.backup {
                    if backup.connected { connected(backup) } else { setup(backup) }
                } else {
                    Text("Shelf’s local service isn’t responding.").foregroundStyle(.secondary)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(18)
        }
        .scrollBounceBehavior(.basedOnSize)
        .task {
            // The panel and main window refresh the status only while they are open.
            while !Task.isCancelled {
                await model.poll()
                try? await Task.sleep(for: .seconds(3))
            }
        }
        .onDisappear { code = "" }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            finderEnabled = FIFinderSyncController.isExtensionEnabled
        }
        .sheet(item: $list) { BackupListView(list: $0) }
        .confirmationDialog("Disconnect this Mac from Keeps?", isPresented: $confirmDisconnect) {
            Button("Disconnect", role: .destructive) { send("/api/backup/disconnect", [:]) }
        } message: {
            Text("Backup stops. Files already in Keeps stay there, and nothing on this Mac changes.")
        }
    }

    @ViewBuilder private func setup(_ backup: BackupStatus) -> some View {
        Text("Back up to Keeps").font(.headline)
        Text("Shelf can keep a copy of these folders in your Keeps library. It never changes or deletes files on this Mac.")
            .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
        ForEach(backup.locations) { location in
            Toggle(location.name, isOn: Binding(
                get: { !folders.contains(location.name) },
                set: { if $0 { folders.remove(location.name) } else { folders.insert(location.name) } }))
        }
        Divider()
        Text("In Keeps, open Backups → Connect a computer. Then paste the code here.")
            .font(.callout).fixedSize(horizontal: false, vertical: true)
        SecureField("Connection code", text: $code).textFieldStyle(.roundedBorder).onSubmit(connect)
        Text("The code is saved in macOS Keychain. It can only add to this Mac’s backup.")
            .font(.caption).foregroundStyle(.secondary)
        privacyNote
        HStack {
            Spacer()
            if busy { ProgressView().controlSize(.small) }
            Button("Connect and Start Backup", action: connect)
                .buttonStyle(.borderedProminent)
                .disabled(busy || code.isEmpty || folders.count == backup.locations.count)
        }
    }

    @ViewBuilder private func connected(_ backup: BackupStatus) -> some View {
        HStack(alignment: .firstTextBaseline) {
            VStack(alignment: .leading, spacing: 3) {
                Text(backup.name).font(.headline)
                Text("Backs up to \(backup.host)").font(.caption).foregroundStyle(.secondary)
            }
            Spacer()
            Toggle("Back up this Mac", isOn: Binding(
                get: { backup.enabled }, set: { send("/api/backup/settings", ["enabled": $0]) }))
                .labelsHidden().toggleStyle(.switch).disabled(busy)
        }
        if !backup.problem.isEmpty {
            InlineError(title: "Backup is waiting", message: backup.problem) {
                send("/api/backup/settings", ["enabled": true])
            }
        }
        VStack(alignment: .leading, spacing: 6) {
            line("Status", backup.summary)
            if backup.phase == "working" { BackupProgress(backup: backup) }
            line("Backed up", total(backup.totals.done))
            if let last = backup.last_backup_at {
                line("Last file backed up", Date(timeIntervalSince1970: last).formatted(date: .abbreviated, time: .shortened))
            }
            line("Kept on this Mac", total(backup.totals.kept), list: backup.totals.kept.files > 0 ? .kept : nil)
            if backup.totals.failed.files > 0 {
                line("Couldn’t back up", total(backup.totals.failed), list: .failed)
            }
        }
        Divider()
        Text("Folders").font(.headline)
        ForEach(backup.locations) { location in
            Toggle(location.name, isOn: Binding(get: { location.enabled }, set: { enabled in
                let names = backup.locations.filter { $0.name == location.name ? enabled : $0.enabled }.map(\.name)
                send("/api/backup/settings", ["locations": names])
            }))
            .disabled(busy)
        }
        privacyNote
        Divider()
        Text("Finder").font(.headline)
        if finderEnabled {
            Label("Badges show what is backed up.", systemImage: "checkmark.circle").foregroundStyle(.secondary)
        } else {
            Text("Turn on Shelf’s Finder extension to see what is backed up and to choose files with a right-click.")
                .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            Button("Open Extension Settings…") { FIFinderSyncController.showExtensionManagementInterface() }
        }
        Divider()
        Button("Disconnect…") { confirmDisconnect = true }.disabled(busy)
    }

    private var privacyNote: some View {
        Text("Files that look private, such as identity and bank documents, keys and your Personal folder, stay on this Mac. The check can miss some, so use Keep on this Mac for anything you never want uploaded.")
            .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
    }

    private func total(_ total: BackupStatus.Total) -> String {
        "\(total.files.formatted()) \(total.files == 1 ? "file" : "files") · \(total.bytes.formatted(.byteCount(style: .file)))"
    }

    private func line(_ label: String, _ value: String, list: BackupList? = nil) -> some View {
        HStack(alignment: .firstTextBaseline) {
            Text(label)
            Spacer()
            Text(value).foregroundStyle(.secondary).monospacedDigit()
            if let list {
                Button("Show") { self.list = list }.controlSize(.small).accessibilityLabel("Show files: \(label)")
            }
        }
    }

    private func connect() {
        let locations = (model.status?.backup?.locations ?? []).map(\.name).filter { !folders.contains($0) }
        guard !code.isEmpty, !locations.isEmpty else { return }
        send("/api/backup/connect", ["code": code, "locations": locations])
    }

    private func send(_ path: String, _ body: [String: Any]) {
        guard !busy else { return }
        busy = true
        error = nil
        Task {
            defer { busy = false }
            do {
                _ = try await API.shared.post(path, body, as: BackupStatus.self)
                code = ""
            } catch { self.error = error.localizedDescription }
            await model.poll()
        }
    }
}

struct BackupProgress: View {
    let backup: BackupStatus

    var body: some View {
        let done = Double(backup.totals.done.bytes), all = done + Double(backup.totals.waiting.bytes)
        ProgressView(value: all > 0 ? done / all : 0) { EmptyView() } currentValueLabel: {
            Text(backup.current.isEmpty ? "\(backup.totals.waiting.bytes.formatted(.byteCount(style: .file))) left"
                 : "\(backup.current) · \(backup.totals.waiting.bytes.formatted(.byteCount(style: .file))) left")
                .lineLimit(1).truncationMode(.middle)
        }
        .controlSize(.small).accessibilityLabel("Backup progress")
    }
}

enum BackupList: String, Identifiable {
    case kept, failed
    var id: String { rawValue }
    var title: String { self == .kept ? "Kept on this Mac" : "Couldn’t back up" }
    var action: String { self == .kept ? "Back Up" : "Try Again" }
    // Backing up a private file is a choice about that file. Trying again only repeats the attempt.
    var choice: String { self == .kept ? "back_up" : "now" }
}

private struct BackupListView: View {
    @EnvironmentObject private var model: ShelfModel
    @Environment(\.dismiss) private var dismiss
    let list: BackupList
    @State private var items: [BackupItem]?
    @State private var error: String?

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text(list.title).font(.headline)
                Spacer()
                Button("Done") { dismiss() }.keyboardShortcut(.cancelAction)
            }
            .padding(14)
            Divider()
            if let error { InlineError(title: "Couldn’t update the list", message: error).padding(10) }
            if let items {
                List(items) { item in
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(item.name).lineLimit(1).truncationMode(.middle)
                            Text("\(shortFolder(item.folder)) · \(item.reason)")
                                .font(.caption).foregroundStyle(.secondary).lineLimit(1)
                        }
                        Spacer()
                        Button { model.reveal(item.path) } label: {
                            Label("Show in Finder", systemImage: "folder").labelStyle(.iconOnly)
                        }
                        .buttonStyle(.borderless).help("Show in Finder")
                        Button(list.action) { Task { await choose(item) } }.controlSize(.small)
                    }
                    .padding(.vertical, 2)
                }
                if items.count == 500 {
                    Text("Showing the 500 newest files.").font(.caption).foregroundStyle(.secondary).padding(8)
                }
            } else if error == nil {
                ProgressView().controlSize(.small).frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .frame(width: 500, height: 380)
        .task { await load() }
    }

    private func load() async {
        do { items = try await API.shared.get("/api/backup/items?state=\(list.rawValue)", as: [BackupItem].self) }
        catch { self.error = error.localizedDescription }
    }

    private func choose(_ item: BackupItem) async {
        error = nil
        do {
            _ = try await API.shared.post("/api/backup/choose", ["paths": [item.path], "choice": list.choice], as: OK.self)
            items?.removeAll { $0.id == item.id }
        } catch { self.error = error.localizedDescription }
    }
}
