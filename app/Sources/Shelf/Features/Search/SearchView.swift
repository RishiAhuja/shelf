import AppKit
import ImageIO
import SwiftUI

struct SearchView: View {
    @EnvironmentObject private var model: ShelfModel
    let active: Bool
    let detailOpen: Bool
    let showDetails: (FileHit) -> Void
    @State private var selection: String?
    @State private var previewURL: URL?
    @FocusState private var focus: FocusTarget?

    private enum FocusTarget { case query, results }

    var body: some View {
        VStack(spacing: 0) {
            searchBar
            if let error = model.searchState.error {
                InlineError(title: "Search couldn’t finish", message: error, retry: model.retrySearch)
                    .padding(.horizontal, 12)
                    .padding(.bottom, 8)
            }
            filterSummary
            results
            if !model.results.isEmpty { footer }
        }
        .allowsHitTesting(previewURL == nil)
        .accessibilityHidden(!active || detailOpen || previewURL != nil)
        .shelfQuickLook($previewURL)
        .onAppear { if active { focus = .query } }
        .onChange(of: active) { _, active in
            if active {
                restoreFocus()
            } else {
                focus = nil
                previewURL = nil
            }
        }
        .onChange(of: model.query) { _, _ in selection = nil }
        .onChange(of: model.results) { _, hits in
            if let selection, !hits.contains(where: { $0.uid == selection }) { self.selection = nil }
        }
        .onChange(of: detailOpen) { _, open in
            if open { focus = nil } else { restoreFocus() }
        }
        .onChange(of: previewURL) { _, url in
            if url == nil { restoreFocus() }
        }
    }

    private var searchBar: some View {
        HStack(spacing: 8) {
            HStack(spacing: 7) {
                Image(systemName: "magnifyingglass").foregroundStyle(.secondary).accessibilityHidden(true)
                TextField("Search files and photos", text: $model.query)
                    .textFieldStyle(.plain)
                    .focused($focus, equals: .query)
                    .onSubmit {
                        guard active, !detailOpen, previewURL == nil else { return }
                        if let selected, model.searchState == .ready {
                            model.open(selected.path)
                        } else if model.searchState != .ready {
                            model.submitLocalSearch()
                        }
                    }
                    .onKeyPress(.downArrow) {
                        guard !detailOpen, previewURL == nil,
                              let first = model.results.first else { return .ignored }
                        selection = first.uid
                        focus = .results
                        return .handled
                    }
                if !model.query.isEmpty {
                    Button {
                        model.query = ""
                        focus = .query
                    } label: { Image(systemName: "xmark.circle.fill") }
                        .buttonStyle(.borderless)
                        .foregroundStyle(.secondary)
                        .accessibilityLabel("Clear search")
                }
            }
            .padding(8)
            .background(Color(nsColor: .textBackgroundColor), in: RoundedRectangle(cornerRadius: 7))
            .overlay { RoundedRectangle(cornerRadius: 7).strokeBorder(.tertiary) }

            Button("Ask AI", action: model.ask)
                .keyboardShortcut(.return, modifiers: .command)
                .disabled(!active || detailOpen || previewURL != nil || !model.online
                          || model.query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                          || model.searching || model.status?.index?.descriptions.available == false)
                .help("Search with AI (⌘↩)")
        }
        .padding(12)
    }

    @ViewBuilder private var filterSummary: some View {
        let labels = model.filters?.labels ?? []
        if !labels.isEmpty || model.searching || model.asked {
            ScrollView(.horizontal) {
                HStack(spacing: 6) {
                    ForEach(Array(labels.enumerated()), id: \.offset) { _, filter in
                        Text(filter)
                            .font(.caption.weight(.medium))
                            .padding(.horizontal, 8)
                            .padding(.vertical, 3)
                            .background(.quaternary, in: Capsule())
                    }
                    if model.searching {
                        ProgressView().controlSize(.small)
                        Text("Searching with AI…").font(.caption).foregroundStyle(.secondary)
                    } else if model.asked {
                        let ranked = model.results.contains { !($0.why ?? "").isEmpty }
                        Label(ranked ? "AI matches" : "Local results", systemImage: ranked ? "sparkles" : "magnifyingglass")
                            .font(.caption).foregroundStyle(.secondary)
                    }
                }
                .padding(.horizontal, 12)
            }
            .scrollIndicators(.hidden)
            .padding(.bottom, 8)
            .accessibilityLabel(labels.isEmpty ? "Search mode" : "Applied filters")
        }
    }

    @ViewBuilder private var results: some View {
        if !model.results.isEmpty {
            ScrollViewReader { proxy in
                List(selection: $selection) {
                    ForEach(model.results, id: \.uid) { hit in
                        SearchRow(hit: hit, showDetails: { showDetails(hit) }, preview: { preview(hit) })
                            .tag(hit.uid)
                            .id(hit.uid)
                            .listRowInsets(EdgeInsets(top: 6, leading: 12, bottom: 6, trailing: 12))
                    }
                }
                .listStyle(.plain)
                .scrollContentBackground(.hidden)
                .focused($focus, equals: .results)
                .onChange(of: selection) { _, id in
                    if let id, focus == .results { proxy.scrollTo(id) }
                }
                .onKeyPress(.space) {
                    guard previewURL == nil, !detailOpen, let selected else { return .ignored }
                    preview(selected)
                    return .handled
                }
                .onKeyPress(keys: [.return], phases: .down) { press in
                    guard press.modifiers.isEmpty, previewURL == nil, !detailOpen,
                          model.searchState == .ready, let selected else { return .ignored }
                    model.open(selected.path)
                    return .handled
                }
            }
        } else if model.searchState == .loading {
            ProgressView(model.searching ? "Searching with AI…" : "Searching…")
                .controlSize(.small).frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if model.searchState.error != nil {
            Spacer()
        } else if model.searchState == .ready {
            let filtered = !(model.filters?.labels ?? []).isEmpty
            PaneMessage(title: filtered ? "No files match these filters" : "No matches",
                        icon: "magnifyingglass",
                        message: filtered ? "Remove or change a filter in your search." : "Try a different name, topic, or phrase.")
        } else if !model.online {
            PaneMessage(title: model.connection == .connecting ? "Connecting to Shelf" : "Shelf is offline",
                        icon: "magnifyingglass", message: "Find connection details in Status.")
        } else {
            PaneMessage(title: "Find a file", icon: "magnifyingglass",
                        message: model.query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                            ? "Search by name, topic, date, or place." : "Type at least two characters to search.")
        }
    }

    private var footer: some View {
        HStack(spacing: 10) {
            Text("\(model.results.count.formatted()) results")
                .font(.caption).foregroundStyle(.secondary)
            if !model.asked, model.results.count >= model.searchLimit {
                Button("Show more", action: model.showMoreResults)
                    .buttonStyle(.borderless).disabled(model.searchState == .loading)
            }
            Spacer(minLength: 0)
            Button("Quick Look") { if let selected { preview(selected) } }.disabled(selected == nil)
            Button("Details") { if let selected { showDetails(selected) } }.disabled((selected?.id ?? 0) <= 0)
        }
        .controlSize(.small)
        .padding(.horizontal, 12)
        .padding(.vertical, 7)
        .background(alignment: .top) { VStack { Divider(); Spacer(minLength: 0) } }
    }

    private var selected: FileHit? { model.results.first { $0.uid == selection } }

    private func preview(_ hit: FileHit) {
        selection = hit.uid
        previewURL = URL(fileURLWithPath: hit.path)
    }

    private func restoreFocus() {
        if active, !detailOpen { focus = selection == nil ? .query : .results }
    }
}

private struct SearchRow: View {
    @EnvironmentObject private var model: ShelfModel
    let hit: FileHit
    let showDetails: () -> Void
    let preview: () -> Void
    @State private var thumbnail: NSImage?

    var body: some View {
        HStack(alignment: .center, spacing: 10) {
            Image(nsImage: thumbnail ?? NSWorkspace.shared.icon(forFile: hit.path))
                .resizable().scaledToFit().frame(width: 32, height: 32)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                Text(hit.title.flatMap { $0.isEmpty ? nil : $0 } ?? hit.name)
                    .font(.callout.weight(.semibold)).lineLimit(1)
                Text(location).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                if let evidence {
                    Text(evidence).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                }
            }
            Spacer(minLength: 0)
        }
        .contentShape(Rectangle())
        .onTapGesture(count: 2) { model.open(hit.path) }
        .contextMenu {
            Button("Open") { model.open(hit.path) }
            Button("Quick Look", action: preview)
            if hit.id > 0 { Button("Details and context…", action: showDetails) }
            Divider()
            Button("Show in Finder") { model.reveal(hit.path) }
            Button("Copy Path") { model.copy(hit.path) }
        }
        .task(id: hit.path) {
            guard hit.kind == "image" else { return }
            let url = URL(fileURLWithPath: hit.path)
            let image: CGImage? = await Task.detached(priority: .utility) {
                guard let source = CGImageSourceCreateWithURL(url as CFURL, nil) else { return nil }
                return CGImageSourceCreateThumbnailAtIndex(source, 0, [
                    kCGImageSourceCreateThumbnailFromImageAlways: true,
                    kCGImageSourceCreateThumbnailWithTransform: true,
                    kCGImageSourceThumbnailMaxPixelSize: 96,
                ] as CFDictionary)
            }.value
            if let image, !Task.isCancelled { thumbnail = NSImage(cgImage: image, size: .zero) }
        }
    }

    private var location: String {
        let type = URL(fileURLWithPath: hit.name).pathExtension.uppercased()
        if hit.kind == "image" {
            let capture = [hit.country, hit.captured_at.map { String($0.prefix(10)) }]
                .compactMap { $0 }.filter { !$0.isEmpty }
            if !capture.isEmpty { return capture.joined(separator: " · ") }
        }
        return [type, shortFolder(hit.folder)].filter { !$0.isEmpty }.joined(separator: " · ")
    }

    private var evidence: String? {
        if let why = hit.why, !why.isEmpty { return why }
        if let match = hit.match_detail, !match.isEmpty {
            if !match.hasPrefix("File name ·"), !match.hasPrefix("Title ·") { return match }
        }
        if let note = hit.user_note, !note.isEmpty { return "Your note · \(note)" }
        return nil
    }
}
