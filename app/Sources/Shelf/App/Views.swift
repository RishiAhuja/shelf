import AppKit
import SwiftUI

enum Tab: String, CaseIterable {
    case search = "Search", recent = "Recent", inbox = "Inbox", status = "Status"
}

struct ContentView: View {
    @EnvironmentObject private var model: ShelfModel
    @Environment(\.openWindow) private var openWindow
    let panel: Bool
    @State private var tab: Tab
    @State private var detail: Detail?
    @State private var updatesID = UUID()

    init(panel: Bool, initialTab: Tab = .search) {
        self.panel = panel
        _tab = State(initialValue: initialTab)
    }

    private struct Detail: Equatable {
        let id: Int
        let matchReason: String?
    }

    var body: some View {
        VStack(spacing: 0) {
            header
            Divider()
            if panel {
                pages
                    .allowsHitTesting(detail == nil)
                    .accessibilityHidden(detail != nil)
                    .overlay { if let detail { inspector(detail) } }
            } else {
                HStack(spacing: 0) {
                    pages
                    if let detail {
                        Divider()
                        inspector(detail).frame(width: 315)
                    }
                }
            }
        }
        .frame(minWidth: panel ? 460 : 680, maxWidth: panel ? 460 : .infinity,
               minHeight: panel ? 520 : 440, maxHeight: panel ? 520 : .infinity)
        .background(Color(nsColor: .windowBackgroundColor))
        .onAppear { model.windowAppeared(updatesID) }
        .onDisappear { model.windowDisappeared(updatesID) }
    }

    private var header: some View {
        HStack(spacing: 10) {
            Picker("View", selection: $tab) {
                ForEach(Tab.allCases, id: \.self) { tab in
                    if tab == .inbox, let count = model.status?.counts.inbox, count > 0 {
                        Text("Inbox \(count.formatted())").tag(tab)
                    } else {
                        Text(tab.rawValue).tag(tab)
                    }
                }
            }
            .labelsHidden()
            .pickerStyle(.segmented)
            .fixedSize()
            .onChange(of: tab) { _, _ in detail = nil }

            Spacer(minLength: 0)
            connectionLabel
            Button {
                openWindow(id: "settings")
                NSApp.activate(ignoringOtherApps: true)
            } label: {
                Label("Settings", systemImage: "gearshape").labelStyle(.iconOnly)
            }
            .buttonStyle(.borderless)
            .keyboardShortcut(",", modifiers: .command)
            .help("Shelf Settings (⌘,)")
            .accessibilityLabel("Shelf Settings")
            if panel {
                Button {
                    openWindow(id: "main")
                    NSApp.activate(ignoringOtherApps: true)
                } label: {
                    Label("Open Shelf", systemImage: "macwindow").labelStyle(.iconOnly)
                }
                .buttonStyle(.borderless)
                .help("Open Shelf in a window")
                .accessibilityLabel("Open Shelf")
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
    }

    private var connectionLabel: some View {
        let label: String
        let image: String
        switch model.connection {
        case .connecting: (label, image) = ("Connecting", "ellipsis.circle")
        case .offline: (label, image) = ("Offline", "exclamationmark.circle")
        case .ready:
            (label, image) = model.status?.paused == true
                ? ("Filing paused", "pause.circle")
                : ("Ready", "checkmark.circle")
        }
        return Label(label, systemImage: image)
            .font(.caption)
            .foregroundStyle(.secondary)
            .fixedSize()
    }

    private var pages: some View {
        ZStack {
            // Keep Search mounted so returning from another tab preserves its selection and scroll.
            SearchView(active: tab == .search, detailOpen: detail != nil) { hit in
                detail = Detail(id: hit.id, matchReason: [hit.why, hit.match_detail].compactMap { $0 }.first { !$0.isEmpty })
            }
            .opacity(tab == .search ? 1 : 0)
            .allowsHitTesting(tab == .search)
            .accessibilityHidden(tab != .search)

            switch tab {
            case .search: EmptyView()
            case .recent: RecentView { detail = Detail(id: $0, matchReason: nil) }
            case .inbox: InboxView()
            case .status: StatusView()
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private func inspector(_ detail: Detail) -> some View {
        FileNoteEditor(fileID: detail.id, matchReason: detail.matchReason) { self.detail = nil }
            .id(detail.id)
            .background(Color(nsColor: .windowBackgroundColor))
    }
}

struct PaneMessage: View {
    let title: String
    let icon: String
    let message: String

    var body: some View {
        VStack(spacing: 6) {
            Image(systemName: icon).font(.title2).foregroundStyle(.secondary).accessibilityHidden(true)
            Text(title).font(.headline)
            Text(message).font(.callout).foregroundStyle(.secondary)
        }
        .multilineTextAlignment(.center)
        .padding(24)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

struct InlineError: View {
    let title: String
    let message: String
    var retry: (() -> Void)? = nil

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            VStack(alignment: .leading, spacing: 3) {
                Label(title, systemImage: "exclamationmark.circle").font(.callout.weight(.semibold))
                if !message.isEmpty {
                    Text(message).font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                }
            }
            Spacer(minLength: 0)
            if let retry { Button("Retry", action: retry).controlSize(.small) }
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 7))
    }
}

func shortFolder(_ path: String) -> String {
    guard !path.isEmpty, path != "." else { return "Downloads" }
    return path.split(separator: "/").suffix(2).joined(separator: " › ")
}
