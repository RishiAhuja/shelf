import AppKit
import SwiftUI

struct StatusView: View {
    @EnvironmentObject private var model: ShelfModel
    @State private var showDetails = false
    @State private var showUsage = false
    @State private var showIssues = false

    var body: some View {
        VStack(spacing: 0) {
            if model.online, let status = model.status {
                ScrollView {
                    VStack(alignment: .leading, spacing: 15) {
                        if let error = model.statusError {
                            InlineError(title: "Couldn’t update Shelf", message: error)
                        }
                        indexSection(status)
                        filingSection(status)
                        if let backup = status.backup, backup.connected { backupSection(backup) }
                        disclosures(status)
                    }
                    .frame(maxWidth: 620)
                    .frame(maxWidth: .infinity)
                    .padding(14)
                }
                .scrollBounceBehavior(.basedOnSize)
            } else {
                connectionView
            }
            Divider()
            footer
        }
        .allowsHitTesting(!showIssues)
        .accessibilityHidden(showIssues)
        .overlay {
            if showIssues { ExtractionIssuesView { showIssues = false } }
        }
    }

    private var connectionView: some View {
        VStack(spacing: 9) {
            if model.connection == .connecting {
                ProgressView("Connecting to Shelf…").controlSize(.small)
            } else {
                Label("Shelf is offline", systemImage: "exclamationmark.circle").font(.headline)
                Text("The local service isn’t responding.")
                    .font(.callout).foregroundStyle(.secondary)
                if !model.service.lastExit.isEmpty {
                    Text(model.service.lastExit).font(.caption).foregroundStyle(.secondary)
                }
                HStack {
                    Button("Reconnect") { Task { await model.poll() } }
                    Button("Restart service") {
                        model.service.restart()
                        Task { await model.poll() }
                    }
                }
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private func indexSection(_ status: Status) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Search index").font(.headline)
            statusLine("Files searchable", status.counts.indexed.formatted())
            if let index = status.index {
                descriptions(index.descriptions)
                if let text = index.visuals { extraction(text) }
                if index.scan.active {
                    if index.scan.total > 0 {
                        ProgressView(value: Double(index.scan.checked), total: Double(index.scan.total)) {
                            Text("Scanning Downloads")
                        } currentValueLabel: {
                            Text("\(index.scan.checked.formatted()) of \(index.scan.total.formatted()) checked")
                        }
                        .controlSize(.small)
                    } else {
                        ProgressView("Scanning Downloads…").controlSize(.small)
                    }
                } else if index.scan.state == "error" {
                    InlineError(title: "Rescan couldn’t finish", message: index.scan.error, retry: model.reindex)
                }
            }
        }
    }

    private func descriptions(_ index: IndexStatus.Descriptions) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            statusLine("AI descriptions", descriptionPhase(index))
            if index.remaining > 0 && index.available && (index.enabled || index.running) {
                ProgressView(value: Double(index.completed + index.failed), total: Double(index.total))
                    .controlSize(.small).accessibilityLabel("AI description progress")
                Text("\(index.completed.formatted()) described · \(index.remaining.formatted()) remaining")
                    .font(.caption).foregroundStyle(.secondary)
                Text("Resumes when Shelf starts again.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            if index.failed > 0 {
                HStack {
                    Label("\(index.failed.formatted()) failed", systemImage: "exclamationmark.circle")
                    Spacer()
                    if index.available {
                        Button(index.enabled ? "Retry descriptions" : "Queue retry") {
                            model.setDescriptions(enabled: index.enabled, retry: true)
                        }
                        .disabled(model.updatingIndex)
                    }
                }
                .font(.caption).controlSize(.small)
            }
        }
    }

    private func descriptionPhase(_ index: IndexStatus.Descriptions) -> String {
        if !index.available { return "Unavailable" }
        if index.running && !index.enabled { return "Finishing current work" }
        if !index.enabled { return index.remaining > 0 ? "Paused · \(index.remaining.formatted()) queued" : "Off" }
        if index.retrying { return "Waiting to retry" }
        if index.remaining > 0 {
            if index.running { return "Describing files" }
            if index.waiting == index.remaining { return "Waiting for text extraction" }
            return "\(index.remaining.formatted()) queued"
        }
        if index.failed > 0 { return "Needs attention" }
        return index.completed == 0 ? "Ready" : "Up to date"
    }

    private func extraction(_ index: IndexStatus.Visuals) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            statusLine("Image and PDF text", extractionPhase(index))
            if index.available && index.remaining > 0 {
                ProgressView(value: Double(index.completed + index.failed), total: Double(index.total))
                    .controlSize(.small).accessibilityLabel("Local text extraction progress")
            }
            if index.failed > 0 {
                Button {
                    showIssues = true
                } label: {
                    Label("Review \(index.failed.formatted()) unreadable files", systemImage: "doc.text.magnifyingglass")
                }
                .buttonStyle(.borderless).font(.caption)
            }
        }
    }

    private func extractionPhase(_ index: IndexStatus.Visuals) -> String {
        if !index.available { return "Unavailable" }
        if index.remaining > 0 { return "\(index.remaining.formatted()) remaining" }
        if index.failed > 0 { return "Needs review" }
        return index.completed == 0 ? "Ready" : "Up to date"
    }

    private func filingSection(_ status: Status) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Divider()
            Text("Automation").font(.headline)
            if let descriptions = status.index?.descriptions, descriptions.available {
                automationSwitch("Automatically describe files", isOn: Binding(
                    get: { model.status?.index?.descriptions.enabled ?? descriptions.enabled },
                    set: { model.setDescriptions(enabled: $0) }
                ))
            }
            automationSwitch("File new downloads", isOn: Binding(
                get: { !(model.status?.paused ?? status.paused) }, set: { model.setPaused(!$0) }
            ))
            if !status.paused {
                HStack {
                    Text("Wait before filing")
                    Spacer()
                    Text(waitLabel(status.grace_minutes)).foregroundStyle(.secondary).monospacedDigit()
                        .accessibilityHidden(true)
                    Stepper("Wait before filing", value: Binding(
                        get: { model.status?.grace_minutes ?? status.grace_minutes }, set: model.setGrace
                    ), in: 0...60, step: 1)
                    .labelsHidden()
                    .accessibilityValue(waitLabel(status.grace_minutes))
                    .disabled(model.updatingIndex)
                    .controlSize(.small)
                }
            }
            if !status.processing.isEmpty {
                Label("Filing \(status.processing)…", systemImage: "arrow.right.circle")
                    .font(.caption).lineLimit(1)
            }
            if !status.paused && !status.pending.isEmpty {
                HStack {
                    Text("\(status.pending.count.formatted()) waiting to be filed")
                        .help(status.pending.prefix(10).map(\.name).joined(separator: "\n"))
                    Spacer()
                    Button("File now", action: model.fileNow).disabled(model.updatingIndex)
                }
                .font(.caption).controlSize(.small)
            }
            if !status.last_error.isEmpty {
                InlineError(title: "Filing needs attention", message: status.last_error)
            }
        }
    }

    private func backupSection(_ backup: BackupStatus) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Divider()
            Text("Backup to Keeps").font(.headline)
            statusLine("Files backed up", backup.totals.done.files.formatted())
            statusLine("Status", backup.summary)
            if backup.phase == "working" {
                BackupProgress(backup: backup)
            }
            if !backup.problem.isEmpty {
                InlineError(title: "Backup is waiting", message: backup.problem)
            }
        }
    }

    private func automationSwitch(_ label: String, isOn: Binding<Bool>) -> some View {
        HStack {
            Text(label).accessibilityHidden(true)
            Spacer()
            Toggle(label, isOn: isOn)
                .labelsHidden()
                .toggleStyle(.switch)
                .controlSize(.small)
                .disabled(model.updatingIndex)
        }
    }

    private func disclosures(_ status: Status) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Divider()
            if let index = status.index {
                DisclosureGroup("Index details", isExpanded: $showDetails) {
                    VStack(spacing: 5) {
                        statusLine("Described by AI", index.descriptions.completed.formatted())
                        statusLine("Descriptions based on metadata", (index.descriptions.metadata_only ?? 0).formatted())
                        statusLine("Excluded from AI", (index.descriptions.kept_local ?? 0).formatted())
                        if let visuals = index.visuals {
                            statusLine("Image and PDF text indexed locally", visuals.completed.formatted())
                        }
                    }
                    .font(.caption).padding(.top, 6)
                }
            }
            DisclosureGroup("AI usage", isExpanded: $showUsage) {
                VStack(spacing: 5) {
                    statusLine("Last 24 hours", usage(status.usage_24h))
                    statusLine("All time", usage(status.usage_total))
                    Text("Estimated cost in USD").frame(maxWidth: .infinity, alignment: .leading)
                        .foregroundStyle(.secondary)
                }
                .font(.caption).padding(.top, 6)
            }
        }
    }

    private var footer: some View {
        HStack {
            Button("Rescan Downloads", action: model.reindex)
                .disabled(!model.online || model.updatingIndex || model.status?.index?.scan.active == true)
            Button("Open Downloads") { model.open(model.downloadsPath) }
            Spacer()
            if model.updatingIndex { ProgressView().controlSize(.small) }
            Menu {
                Button("Open Logs") {
                    model.open(FileManager.default.homeDirectoryForCurrentUser.path + "/Library/Logs/Shelf")
                }
                Button("Quit Shelf") { NSApp.terminate(nil) }
            } label: {
                Label("More actions", systemImage: "ellipsis.circle").labelStyle(.iconOnly)
            }
            .fixedSize().accessibilityLabel("More actions")
        }
        .controlSize(.small)
        .padding(.horizontal, 14)
        .padding(.vertical, 8)
    }

    private func usage(_ usage: Usage) -> String {
        let cost = usage.cost_usd.formatted(.currency(code: "USD").precision(.fractionLength(2...4)))
        let unpriced = usage.unpriced_calls ?? 0
        let total = "\(cost) · \(usage.calls.formatted()) calls"
        return unpriced > 0 ? "\(total) · \(unpriced) unpriced" : total
    }

    private func statusLine(_ label: String, _ value: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Text(label)
            Spacer(minLength: 0)
            Text(value).foregroundStyle(.secondary).monospacedDigit()
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(label)
        .accessibilityValue(value)
    }

    private func waitLabel(_ minutes: Double) -> String {
        if minutes == 0 { return "Immediately" }
        return "\(minutes.formatted(.number.precision(.fractionLength(0...1)))) min"
    }
}

private struct ExtractionIssuesView: View {
    @EnvironmentObject private var model: ShelfModel
    let close: () -> Void

    var body: some View {
        VStack(spacing: 0) {
            VStack(alignment: .leading, spacing: 5) {
                HStack {
                    Text("Unreadable image and PDF text").font(.headline)
                    Spacer()
                    Button("Done", action: close).keyboardShortcut(.cancelAction)
                }
                Text("You can still search for these files by name or other indexed information.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            .padding(14)
            Divider()
            if let error = model.extractionState.error {
                InlineError(title: "Couldn’t load unreadable files", message: error) {
                    Task { await model.loadExtractionIssues() }
                }
                .padding(10)
                Spacer()
            } else if model.extractionState == .loading || model.extractionState == .idle {
                ProgressView("Loading files…").controlSize(.small)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if model.extractionIssues.isEmpty {
                PaneMessage(title: "No extraction issues", icon: "checkmark.circle",
                            message: "Shelf found no files that need review.")
            } else {
                List(model.extractionIssues) { file in
                    HStack {
                        VStack(alignment: .leading, spacing: 3) {
                            Text(file.name).font(.callout.weight(.semibold)).lineLimit(1)
                            Text(shortFolder(file.folder)).font(.caption).foregroundStyle(.secondary)
                        }
                        Spacer()
                        Button("Open") { model.open(file.path) }.buttonStyle(.borderless)
                        Button {
                            model.reveal(file.path)
                        } label: {
                            Label("Show in Finder", systemImage: "folder").labelStyle(.iconOnly)
                        }
                        .buttonStyle(.borderless).help("Show in Finder").accessibilityLabel("Show in Finder")
                    }
                    .padding(.vertical, 3)
                }
                .listStyle(.plain).scrollContentBackground(.hidden)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color(nsColor: .windowBackgroundColor))
        .task { await model.loadExtractionIssues() }
    }
}
