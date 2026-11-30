import AppKit
import ImageIO
import SwiftUI

enum Tab: String, CaseIterable { case search = "Search", recent = "Recent", inbox = "Inbox", status = "Status" }

struct ContentView: View {
    @EnvironmentObject var m: ShelfModel
    @State private var tab: Tab = .search
    @State private var noteFileID: Int?
    @State private var matchReason: String?

    var body: some View {
        VStack(spacing: 0) {
            if let fileID = noteFileID {
                FileNoteEditor(fileID: fileID, matchReason: matchReason) { noteFileID = nil }
                    .id(fileID)
            } else {
                mainContent
            }
        }
        .frame(width: 460, height: 560)
    }

    private var mainContent: some View {
        VStack(spacing: 0) {
            HStack {
                Picker("", selection: $tab) {
                    ForEach(Tab.allCases, id: \.self) { t in
                        Text(t == .inbox && (m.status?.counts.inbox ?? 0) > 0
                             ? "Inbox (\(m.status!.counts.inbox))" : t.rawValue).tag(t)
                    }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                Circle().fill(m.online ? (m.status?.paused == true ? .orange : .green) : .red)
                    .frame(width: 8, height: 8)
                    .help(m.online ? (m.status?.paused == true ? "Paused" : "Running") : "Service not reachable")
            }
            .padding(10)
            Divider()
            Group {
                switch tab {
                case .search: SearchView { file in
                    matchReason = [file.why, file.match_detail].compactMap { $0 }.first { !$0.isEmpty }
                    noteFileID = file.id
                }
                case .recent: RecentView {
                    matchReason = nil
                    noteFileID = $0
                }
                case .inbox: InboxView()
                case .status: StatusView()
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
            if !m.error.isEmpty {
                Divider()
                Text(m.error).font(.caption).foregroundStyle(.red).padding(6)
                    .onTapGesture { m.error = "" }
            }
        }
    }
}

// MARK: - Search

struct SearchView: View {
    private enum Focus { case field, results }

    @EnvironmentObject var m: ShelfModel
    let editContext: (FileHit) -> Void
    @FocusState private var focus: Focus?
    @State private var selection: String?
    @State private var previewURL: URL?

    private var selected: FileHit? { m.results.first { $0.uid == selection } }

    var body: some View {
        VStack(spacing: 8) {
            HStack {
                Image(systemName: "magnifyingglass").foregroundStyle(.secondary)
                TextField("Find a download", text: $m.query)
                    .textFieldStyle(.plain)
                    .focused($focus, equals: .field)
                    .onChange(of: m.query) { _, _ in m.queryChanged() }
                    .onSubmit { m.ask() }
                    .onKeyPress(.downArrow) {
                        guard let first = m.results.first else { return .ignored }
                        selection = first.uid
                        focus = .results
                        return .handled
                    }
                if m.searching { ProgressView().controlSize(.small) }
                Button { m.ask() } label: { Label("Ask AI", systemImage: "sparkle.magnifyingglass") }
                    .disabled(m.query.trimmingCharacters(in: .whitespaces).isEmpty || m.searching
                              || m.status?.index?.descriptions.available == false)
            }
            .padding(8)
            .background(RoundedRectangle(cornerRadius: 8).fill(Color(nsColor: .textBackgroundColor)))
            .padding(.horizontal, 10)
            .padding(.top, 10)

            if m.results.isEmpty {
                Spacer()
                Text(m.query.isEmpty ? "Search by file name, topic, place, or date."
                     : m.searching ? "Looking for matches…" : "No matching downloads.")
                    .multilineTextAlignment(.center).foregroundStyle(.secondary).font(.callout)
                Spacer()
            } else {
                if m.asked {
                    let ranked = m.results.contains { !($0.why ?? "").isEmpty }
                    Text(ranked ? "AI matches" : "Local matches")
                        .font(.caption).foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, 14)
                }
                List(selection: $selection) {
                    ForEach(m.results, id: \.uid) { f in
                        FileRow(f: f, editContext: editContext) { previewURL = URL(fileURLWithPath: f.path) }
                            .tag(f.uid)
                    }
                    if !m.asked && m.results.count >= m.searchLimit {
                        Button("Show more results") { m.showMoreResults() }
                    }
                }
                .listStyle(.plain)
                .focused($focus, equals: .results)
                .onKeyPress(.space) {
                    guard let selected else { return .ignored }
                    previewURL = URL(fileURLWithPath: selected.path)
                    return .handled
                }
                .onKeyPress(.return) {
                    guard let selected else { return .ignored }
                    m.open(selected.path)
                    return .handled
                }
                if let selected {
                    HStack {
                        Button("Quick Look") { previewURL = URL(fileURLWithPath: selected.path) }
                        if selected.id > 0 {
                            Button("Details") { editContext(selected) }
                        }
                        Spacer()
                    }
                    .controlSize(.small)
                    .padding(.horizontal, 12).padding(.bottom, 8)
                }
            }
        }
        .shelfQuickLook($previewURL)
        .onAppear { focus = .field }
    }
}

struct FileRow: View {
    @EnvironmentObject var m: ShelfModel
    let f: FileHit
    let editContext: (FileHit) -> Void
    let quickLook: () -> Void
    @State private var preview: NSImage?

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Image(nsImage: preview ?? NSWorkspace.shared.icon(forFile: f.path))
                .resizable().scaledToFit().frame(width: 36, height: 36)
            VStack(alignment: .leading, spacing: 2) {
                Text(displayTitle).font(.system(size: 13, weight: .semibold)).lineLimit(2)
                Text(location).font(.caption).foregroundStyle(.secondary).lineLimit(1).truncationMode(.head)
                if let detail = detail {
                    Text(detail).font(.caption).lineLimit(2)
                }
                if let why = f.why, !why.isEmpty {
                    Text(why).font(.caption).foregroundStyle(Color.accentColor).lineLimit(2)
                }
            }
            Spacer(minLength: 0)
        }
        .contentShape(Rectangle())
        .onTapGesture(count: 2) { m.open(f.path) }
        .contextMenu {
            Button("Open") { m.open(f.path) }
            Button("Quick Look", action: quickLook)
            Button("Show in Finder") { m.reveal(f.path) }
            Button("Copy Path") { m.copy(f.path) }
            if f.id > 0 {
                Divider()
                Button("Details and context…") { editContext(f) }
            }
        }
        .task(id: f.path) {
            guard f.kind == "image" else { return }
            let path = f.path
            let bitmap = await Task.detached(priority: .utility) {
                let url = URL(fileURLWithPath: path) as CFURL
                guard let source = CGImageSourceCreateWithURL(url, nil) else { return nil as CGImage? }
                return CGImageSourceCreateThumbnailAtIndex(source, 0, [
                    kCGImageSourceCreateThumbnailFromImageAlways: true,
                    kCGImageSourceCreateThumbnailWithTransform: true,
                    kCGImageSourceThumbnailMaxPixelSize: 96,
                ] as CFDictionary)
            }.value
            if let bitmap, !Task.isCancelled {
                preview = NSImage(cgImage: bitmap, size: .zero)
            }
        }
        .help(f.path)
    }

    private var displayTitle: String {
        guard let title = f.title, !title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            return f.name
        }
        return title
    }

    private var location: String {
        if f.kind == "image" {
            let metadata = [f.country, f.captured_at.map { String($0.prefix(10)) }]
                .compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ")
            if !metadata.isEmpty { return metadata }
        }
        let folder = f.folder == "." ? "Downloads" : f.folder
        return displayTitle == f.name ? folder : "\(folder) / \(f.name)"
    }

    private var detail: String? {
        [f.user_note, f.visual_caption, f.summary, f.excerpt].compactMap { $0 }.first { !$0.isEmpty }
    }
}

// MARK: - Recent

struct RecentView: View {
    @EnvironmentObject var m: ShelfModel
    let editContext: (Int) -> Void
    static let fmt: RelativeDateTimeFormatter = { let f = RelativeDateTimeFormatter(); f.unitsStyle = .short; return f }()

    var body: some View {
        if m.events.isEmpty {
            VStack { Spacer(); Text("Nothing filed yet.").foregroundStyle(.secondary); Spacer() }
        } else {
            List(m.events) { e in
                HStack(alignment: .top) {
                    Image(systemName: icon(e.kind)).foregroundStyle(color(e.kind)).frame(width: 18)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(e.title ?? "").font(.system(size: 12, weight: .semibold)).lineLimit(1)
                        Text(e.message ?? "").font(.caption).foregroundStyle(.secondary).lineLimit(3)
                        Text(Self.fmt.localizedString(for: Date(timeIntervalSince1970: e.ts), relativeTo: Date()))
                            .font(.caption2).foregroundStyle(.tertiary)
                    }
                    Spacer()
                    if let fileID = e.file_id, e.undone == 0, ["filed", "approved"].contains(e.kind) {
                        Button("Add context") { editContext(fileID) }
                            .buttonStyle(.borderless).font(.caption)
                    }
                    if let p = e.finalPath, e.undone == 0, e.kind != "undone" {
                        Button { m.reveal(p) } label: { Image(systemName: "folder") }.buttonStyle(.borderless)
                            .help("Show in Finder")
                    }
                    if ["filed", "approved", "inbox"].contains(e.kind), e.undone == 0 {
                        Button("Undo") { m.undo(e) }.buttonStyle(.borderless).font(.caption)
                    }
                }
                .opacity(e.undone == 1 ? 0.5 : 1)
            }
            .listStyle(.plain)
        }
    }

    func icon(_ k: String) -> String {
        ["filed": "checkmark.circle.fill", "approved": "checkmark.seal.fill", "inbox": "questionmark.circle.fill",
         "undone": "arrow.uturn.backward.circle", "error": "exclamationmark.triangle.fill"][k] ?? "circle"
    }
    func color(_ k: String) -> Color {
        ["filed": .green, "approved": .green, "inbox": .orange, "undone": .secondary, "error": .red][k] ?? .secondary
    }
}

struct FileNoteEditor: View {
    @EnvironmentObject var m: ShelfModel
    let fileID: Int
    let matchReason: String?
    let close: () -> Void
    @State private var entry: FileNote?
    @State private var note = ""
    @State private var error = ""
    @State private var feedback = ""
    @State private var saving = false
    @State private var previewURL: URL?
    @FocusState private var focused: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Button(action: close) { Label("Back", systemImage: "chevron.left") }
                    .buttonStyle(.borderless).disabled(saving)
                Spacer()
                Text("File details").font(.headline)
                Spacer()
            }
            Divider()
            if let entry {
                ScrollView {
                    VStack(alignment: .leading, spacing: 12) {
                        details(entry)
                        Text("Your note").font(.subheadline.weight(.semibold))
                        TextEditor(text: $note)
                            .font(.body).focused($focused).accessibilityLabel("Your note")
                            .disabled(saving)
                            .padding(6)
                            .frame(height: 116)
                            .background(Color(nsColor: .textBackgroundColor), in: RoundedRectangle(cornerRadius: 7))
                            .overlay { RoundedRectangle(cornerRadius: 7).strokeBorder(.quaternary) }
                        if trimmedNote.unicodeScalars.count > 2000 {
                            Text("Keep your note under 2,000 characters.").font(.caption).foregroundStyle(.red)
                        } else if !feedback.isEmpty && trimmedNote == entry.user_note {
                            Text(feedback).font(.caption).foregroundStyle(.secondary)
                        } else if entry.local_only {
                            Text("This note is used for local search.").font(.caption).foregroundStyle(.secondary)
                        } else {
                            Text("Claude can use your note to refresh the description and tags.")
                                .font(.caption).foregroundStyle(.secondary)
                        }
                        Toggle("Keep on this Mac", isOn: Binding(get: { self.entry?.keep_on_mac ?? false },
                            set: { value in Task { await updatePrivacy(value) } }))
                            .disabled(saving)
                            .help("Exclude this file from future Claude requests.")
                        if !error.isEmpty { Text(error).font(.caption).foregroundStyle(.red) }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                HStack {
                    Button("Quick Look") { previewURL = URL(fileURLWithPath: entry.path) }
                    Spacer()
                    if saving { ProgressView().controlSize(.small) }
                    Button("Save note") { Task { await save(entry) } }
                        .buttonStyle(.borderedProminent)
                        .disabled(saving || trimmedNote == entry.user_note || trimmedNote.unicodeScalars.count > 2000)
                }
            } else if !error.isEmpty {
                Text(error).foregroundStyle(.secondary)
                Spacer()
            } else {
                ProgressView().controlSize(.small)
                Spacer()
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .padding(16)
        .shelfQuickLook($previewURL)
        .task {
            do {
                let current = try await API.shared.get("/api/note?id=\(fileID)", as: FileNote.self)
                entry = current
                note = current.user_note
                focused = true
            } catch { self.error = error.localizedDescription }
        }
    }

    private var trimmedNote: String { note.trimmingCharacters(in: .whitespacesAndNewlines) }

    @ViewBuilder private func details(_ entry: FileNote) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            Text(entry.title ?? entry.name).font(.headline).lineLimit(2)
            Text("\(entry.folder) / \(entry.name)").font(.caption).foregroundStyle(.secondary)
            if let original = entry.origin_name, !original.isEmpty, original != entry.name {
                LabeledContent("Original name", value: original).font(.caption)
            }
            let capture = [entry.country, entry.captured_at.map { String($0.prefix(10)) }]
                .compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ")
            if !capture.isEmpty { LabeledContent("Capture", value: capture).font(.caption) }
            if let matchReason {
                LabeledContent("Why it matched", value: matchReason).font(.caption)
            }
            if let summary = entry.summary, !summary.isEmpty {
                Text(entry.described_by_claude ? "Claude description" : "Description")
                    .font(.caption.weight(.semibold)).padding(.top, 3)
                Text(summary).font(.callout).foregroundStyle(.secondary).lineLimit(4)
            }
            if let tags = entry.tags, !tags.isEmpty {
                Text(tags.split(separator: ",").prefix(8).joined(separator: " · "))
                    .font(.caption).foregroundStyle(.secondary).lineLimit(2)
            }
        }
        .textSelection(.enabled)
    }

    private func updatePrivacy(_ enabled: Bool) async {
        saving = true
        error = ""
        defer { saving = false }
        do {
            let saved = try await API.shared.post("/api/privacy", ["id": fileID, "enabled": enabled], as: FileNote.self)
            entry = saved
            feedback = saved.local_only ? "This file stays on this Mac." : "Claude descriptions are available for this file."
        } catch { self.error = error.localizedDescription }
    }

    private func save(_ entry: FileNote) async {
        saving = true
        error = ""
        defer { saving = false }
        do {
            let saved = try await API.shared.post("/api/note", [
                "id": fileID, "note": trimmedNote, "revision": entry.note_revision,
            ], as: FileNote.self)
            self.entry = saved
            note = saved.user_note
            m.showSavedNote(saved)
            if saved.local_only {
                feedback = "Saved for local search."
            } else if m.status?.index?.descriptions.enabled == false || m.status?.index?.descriptions.available == false {
                feedback = "Saved for search. Claude will refresh it when descriptions resume."
            } else {
                feedback = "Saved for search. Claude update queued."
            }
        } catch { self.error = error.localizedDescription }
    }
}

// MARK: - Inbox

struct InboxView: View {
    @EnvironmentObject var m: ShelfModel

    var body: some View {
        if m.inbox.isEmpty {
            VStack { Spacer(); Text("Inbox is empty. Files Shelf isn't sure about wait here.")
                .foregroundStyle(.secondary).font(.callout); Spacer() }
        } else {
            List(m.inbox, id: \.uid) { f in InboxRow(f: f) }
                .listStyle(.plain)
                .task { await m.loadFolders() }
        }
    }
}

struct InboxRow: View {
    @EnvironmentObject var m: ShelfModel
    let f: FileHit
    @State private var folder = ""
    @State private var name = ""

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Image(nsImage: NSWorkspace.shared.icon(forFile: f.path)).resizable().frame(width: 24, height: 24)
                Text(f.name).font(.system(size: 12, weight: .semibold)).lineLimit(1)
                Spacer()
                Button("Open") { m.open(f.path) }.buttonStyle(.borderless).font(.caption)
            }
            if let r = f.reason, !r.isEmpty { Text(r).font(.caption).foregroundStyle(.secondary) }
            HStack {
                TextField("Folder", text: $folder).textFieldStyle(.roundedBorder).font(.caption)
                Menu("Pick") {
                    ForEach(m.folders.filter { folder.isEmpty || $0.localizedCaseInsensitiveContains(folder) }.prefix(40),
                            id: \.self) { p in Button(p) { folder = p } }
                }.frame(width: 60)
            }
            HStack {
                TextField("Name", text: $name).textFieldStyle(.roundedBorder).font(.caption)
                Button("File it") { m.approve(f, folder: folder, name: name) }
                    .buttonStyle(.borderedProminent).disabled(folder.isEmpty)
            }
        }
        .padding(.vertical, 4)
        .onAppear {
            folder = f.suggested_folder ?? ""
            name = f.suggested_name ?? f.name
        }
    }
}

struct OpenWindowButton: View {
    @Environment(\.openWindow) private var openWindow
    var body: some View {
        Button("Open Window") { openWindow(id: "main"); NSApp.activate(ignoringOtherApps: true) }
    }
}

// MARK: - Status

struct StatusView: View {
    @EnvironmentObject var m: ShelfModel
    @State private var showUsage = false

    var body: some View {
        Form {
            if m.online, let s = m.status {
                Section("Search index") {
                    LabeledContent("Files searchable", value: s.counts.indexed.formatted())
                    if let index = s.index {
                        if index.scan.active {
                            if index.scan.total > 0 {
                                ProgressView(value: Double(index.scan.checked), total: Double(index.scan.total)) {
                                    Text("Scanning Downloads")
                                } currentValueLabel: {
                                    Text("\(index.scan.checked.formatted()) of \(index.scan.total.formatted()) files checked")
                                }
                            } else {
                                ProgressView("Scanning Downloads…")
                            }
                        } else if index.scan.state == "error" {
                            Text(index.scan.error).font(.caption).foregroundStyle(.red)
                        }
                        if !index.scan.active || index.descriptions.total > 0 {
                            DescriptionProgress(descriptions: index.descriptions)
                        }
                        if let photos = index.visuals, photos.available, photos.total > 0 {
                            VStack(alignment: .leading, spacing: 6) {
                                LabeledContent("Image and PDF text", value: photos.remaining > 0 ? "Indexing" : "Up to date")
                                if photos.remaining > 0 {
                                    ProgressView(value: Double(photos.completed + photos.failed), total: Double(photos.total))
                                }
                                Text("\(photos.completed.formatted()) indexed on this Mac"
                                     + (photos.failed > 0 ? " · \(photos.failed.formatted()) unreadable" : ""))
                                    .font(.caption).foregroundStyle(.secondary)
                            }
                        }
                    }
                    Button("Rescan Downloads") { m.reindex() }
                        .disabled(m.updatingIndex || s.index?.scan.active == true)
                }
                Section("Automatic filing") {
                    Toggle("File new downloads", isOn: Binding(get: { !s.paused }, set: { m.setPaused(!$0) }))
                    Stepper(value: Binding(get: { m.status?.grace_minutes ?? s.grace_minutes },
                                           set: { m.setGrace($0) }), in: 0...60, step: 1) {
                        Text("Wait \(Int(s.grace_minutes)) min before filing")
                    }
                    if !s.pending.isEmpty {
                        ForEach(s.pending, id: \.self) { p in
                            HStack { Text(p.name).lineLimit(1).truncationMode(.middle); Spacer()
                                Text("in \(p.seconds_left / 60)m \(p.seconds_left % 60)s").foregroundStyle(.secondary) }
                                .font(.caption)
                        }
                        Button("File waiting downloads now") { m.fileNow() }
                    }
                    if !s.processing.isEmpty { Text("Filing \(s.processing)…").font(.caption) }
                    if !s.last_error.isEmpty { Text(s.last_error).font(.caption).foregroundStyle(.red) }
                }
                Section {
                    DisclosureGroup("AI usage", isExpanded: $showUsage) {
                        LabeledContent("Last 24 hours", value: usage(s.usage_24h))
                        LabeledContent("All time", value: usage(s.usage_total))
                    }
                }
            } else {
                Section {
                    Text("Connecting to Shelf…").foregroundStyle(.secondary)
                    if !m.service.lastExit.isEmpty {
                        Text(m.service.lastExit).font(.caption).foregroundStyle(.secondary)
                        Button("Restart service") { m.service.restart() }
                    }
                }
            }
            Section {
                HStack {
                    Button("Downloads") { m.open(FileManager.default.homeDirectoryForCurrentUser.path + "/Downloads") }
                    OpenWindowButton()
                    Spacer()
                    Menu {
                        Button("Open Logs") {
                            m.open(FileManager.default.homeDirectoryForCurrentUser.path + "/Library/Logs/Shelf")
                        }
                        Button("Quit Shelf") { m.service.stop(); NSApp.terminate(nil) }
                    } label: {
                        Image(systemName: "ellipsis.circle")
                    }
                    .fixedSize()
                    .accessibilityLabel("More actions")
                }
            }
        }
        .formStyle(.grouped)
    }

    private func usage(_ usage: Usage) -> String {
        "\(usage.cost_usd.formatted(.currency(code: "USD").precision(.fractionLength(2...4)))) · \(usage.calls.formatted()) calls"
    }
}

struct DescriptionProgress: View {
    @EnvironmentObject var m: ShelfModel
    let descriptions: IndexStatus.Descriptions

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            LabeledContent("Claude descriptions", value: phase)
            if descriptions.total > 0 {
                ProgressView(value: Double(descriptions.completed), total: Double(descriptions.total))
                    .accessibilityLabel("AI description progress")
                Text("\(descriptions.completed.formatted()) of \(descriptions.total.formatted()) eligible files described")
                    .font(.caption).foregroundStyle(.secondary).monospacedDigit()
            }
            if let waiting = descriptions.waiting, waiting > 0 {
                Text("\(waiting.formatted()) waiting for local image or PDF analysis")
                    .font(.caption).foregroundStyle(.secondary)
            }
            if let metadata = descriptions.metadata_only, metadata > 0 {
                Text("\(metadata.formatted()) described from metadata")
                    .font(.caption).foregroundStyle(.secondary)
            }
            if let local = descriptions.kept_local, local > 0 {
                Text("\(local.formatted()) kept local")
                    .font(.caption).foregroundStyle(.secondary)
            }
            if descriptions.failed > 0 {
                Text("\(descriptions.failed.formatted()) could not be described")
                    .font(.caption).foregroundStyle(.secondary)
            }
            if descriptions.available {
                HStack {
                    if descriptions.enabled {
                        Button("Pause") { m.setDescriptions(enabled: false) }
                    } else if descriptions.remaining > 0 {
                        Button(descriptions.completed > 0 ? "Resume" : "Enable Claude descriptions") {
                            m.setDescriptions(enabled: true)
                        }
                    }
                    if descriptions.failed > 0 {
                        Button("Retry failed") { m.setDescriptions(enabled: true, retry: true) }
                    }
                }
                .disabled(m.updatingIndex)
            }
            if descriptions.enabled && (descriptions.remaining > 0 || descriptions.running) {
                Text("Resumes when Shelf starts again.")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
    }

    private var phase: String {
        if !descriptions.available { return "Off" }
        if descriptions.running { return descriptions.enabled ? "Working" : "Finishing current batch" }
        if descriptions.retrying && descriptions.enabled { return "Waiting to retry" }
        if descriptions.remaining == 0 { return descriptions.failed > 0 ? "Needs attention" : "Up to date" }
        if descriptions.enabled && descriptions.waiting == descriptions.remaining { return "Waiting for local analysis" }
        if descriptions.enabled { return "Queued" }
        return descriptions.completed > 0 ? "Paused" : "Ready to start"
    }
}
