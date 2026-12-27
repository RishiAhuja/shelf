import SwiftUI

struct FileNoteEditor: View {
    @EnvironmentObject var m: ShelfModel
    let fileID: Int
    let matchReason: String?
    let close: () -> Void
    @State private var entry: FileNote?
    @State private var note = ""
    @State private var error = ""
    @State private var loading = false
    @State private var feedback = ""
    @State private var saving = false
    @State private var previewURL: URL?

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Button(action: close) { Label("Close details", systemImage: "xmark").labelStyle(.iconOnly) }
                    .buttonStyle(.borderless).disabled(saving)
                    .keyboardShortcut(.cancelAction).disabled(previewURL != nil)
                    .accessibilityLabel("Close details")
                Spacer()
                Text("File details").font(.headline)
                Spacer()
            }
            Divider()
            if let entry {
                ScrollView {
                    VStack(alignment: .leading, spacing: 12) {
                        details(entry)
                        if let backup = entry.backup, !backup.state.isEmpty { backupLine(backup, path: entry.path) }
                        Text("Your note").font(.subheadline.weight(.semibold))
                        TextEditor(text: Binding(get: { note }, set: { value in
                            note = value
                            m.updateNoteDraft(value, for: entry)
                        }))
                            .font(.body).accessibilityLabel("Your note")
                            .scrollContentBackground(.hidden)
                            .disabled(saving)
                            .padding(6)
                            .frame(height: 88)
                            .background(Color(nsColor: .textBackgroundColor), in: RoundedRectangle(cornerRadius: 7))
                            .overlay { RoundedRectangle(cornerRadius: 7).strokeBorder(.quaternary) }
                        if trimmedNote.unicodeScalars.count > 2000 {
                            Text("Keep your note under 2,000 characters.").font(.caption).foregroundStyle(.red)
                        } else if !feedback.isEmpty && trimmedNote == entry.user_note {
                            Text(feedback).font(.caption).foregroundStyle(.secondary)
                        } else if entry.local_only {
                            Text("This note is used for local search.").font(.caption).foregroundStyle(.secondary)
                        } else {
                            Text("The model can use your note to refresh the description and tags.")
                                .font(.caption).foregroundStyle(.secondary)
                        }
                        Toggle("Keep on this Mac", isOn: Binding(get: { self.entry?.keep_on_mac ?? false },
                            set: { value in Task { await updatePrivacy(value) } }))
                            .disabled(saving)
                            .help("Exclude this file from future AI requests and backups.")
                        if !error.isEmpty { InlineError(title: "Couldn’t update the file", message: error) }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                HStack {
                    Button("Quick Look") { previewURL = URL(fileURLWithPath: entry.path) }
                    Menu {
                        Button("Open File") { m.open(entry.path) }
                        Button("Show in Finder") { m.reveal(entry.path) }
                        Button("Copy Path") { m.copy(entry.path) }
                    } label: {
                        Label("File actions", systemImage: "ellipsis.circle").labelStyle(.iconOnly)
                    }
                    .fixedSize().accessibilityLabel("File actions")
                    Spacer()
                    if saving { ProgressView().controlSize(.small) }
                    Button("Save note") { Task { await save(entry) } }
                        .buttonStyle(.borderedProminent)
                        .disabled(saving || trimmedNote == entry.user_note || trimmedNote.unicodeScalars.count > 2000)
                }
            } else if !error.isEmpty {
                InlineError(title: "File details unavailable", message: error) { Task { await load() } }
                Spacer()
            } else {
                ProgressView("Loading details…").controlSize(.small)
                Spacer()
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .padding(16)
        .allowsHitTesting(previewURL == nil)
        .accessibilityHidden(previewURL != nil)
        .shelfQuickLook($previewURL)
        .task { await load() }
    }

    private func load() async {
        guard !loading else { return }
        loading = true
        error = ""
        defer { loading = false }
        do {
            let current = try await API.shared.get("/api/note?id=\(fileID)", as: FileNote.self)
            note = m.noteDraft(for: fileID) ?? current.user_note
            entry = current
        } catch {
            guard !Task.isCancelled else { return }
            self.error = error.localizedDescription
        }
    }

    private var trimmedNote: String { note.trimmingCharacters(in: .whitespacesAndNewlines) }

    @ViewBuilder private func details(_ entry: FileNote) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            Text(entry.title ?? entry.name).font(.headline).lineLimit(2)
            Text(entry.path).font(.caption).foregroundStyle(.secondary)
            if let original = entry.origin_name, !original.isEmpty {
                Text("Original name").font(.caption.weight(.semibold))
                Text(original).font(.caption).foregroundStyle(.secondary)
            } else if entry.title != nil {
                Text("File name").font(.caption.weight(.semibold))
                Text(entry.name).font(.caption).foregroundStyle(.secondary)
            }
            let capture = [entry.country, entry.captured_at.map { String($0.prefix(10)) }]
                .compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ")
            if !capture.isEmpty { LabeledContent("Capture", value: capture).font(.caption) }
            if let matchReason {
                Text("Why it matched").font(.caption.weight(.semibold))
                Text(matchReason).font(.caption).foregroundStyle(.secondary)
            }
            if let summary = entry.summary, !summary.isEmpty {
                Text(entry.described_by_ai ? "AI description" : "Description")
                    .font(.caption.weight(.semibold)).padding(.top, 3)
                Text(summary).font(.callout).foregroundStyle(.secondary)
            }
            if let tags = entry.tags, !tags.isEmpty {
                Text(tags.split(separator: ",").prefix(8).joined(separator: " · "))
                    .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            }
        }
        .textSelection(.enabled)
    }

    private func backupLine(_ backup: FileBackup, path: String) -> some View {
        let (label, icon) = switch backup.state {
        case "done": ("Backed up to Keeps", "checkmark.circle")
        case "waiting": ("Waiting to back up", "arrow.up.circle")
        case "kept": ("Not backed up", "lock")
        default: ("Couldn’t back up", "exclamationmark.circle")
        }
        let date = backup.backed_up_at.map {
            Date(timeIntervalSince1970: $0).formatted(date: .abbreviated, time: .shortened)
        }
        let detail = backup.state == "done" ? date : backup.reason
        return HStack(alignment: .firstTextBaseline) {
            Label([label, detail].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · "), systemImage: icon)
                .foregroundStyle(.secondary)
            Spacer(minLength: 0)
            if backup.in_keeps == true {
                Button("Open in Keeps") { Task { await openInKeeps(path) } }.buttonStyle(.borderless)
            }
        }
        .font(.caption)
    }

    private func openInKeeps(_ path: String) async {
        do {
            let link = try await API.shared.post("/api/backup/link", ["path": path], as: BackupLink.self)
            NSWorkspace.shared.open(link.url)
        } catch { self.error = error.localizedDescription }
    }

    private func updatePrivacy(_ enabled: Bool) async {
        saving = true
        error = ""
        defer { saving = false }
        do {
            let saved = try await API.shared.post("/api/privacy", ["id": fileID, "enabled": enabled], as: FileNote.self)
            entry = saved
            feedback = saved.local_only ? "This file stays on this Mac." : "AI descriptions are available for this file."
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
                feedback = "Saved for search. The description will refresh when AI descriptions resume."
            } else {
                feedback = "Saved for search. AI update queued."
            }
        } catch { self.error = error.localizedDescription }
    }
}
