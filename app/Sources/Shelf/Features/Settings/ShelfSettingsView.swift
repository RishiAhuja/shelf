import ServiceManagement
import SwiftUI

struct ShelfSettingsView: View {
    @EnvironmentObject private var model: ShelfModel
    @State private var tab: SettingsTab = .ai
    @State private var settings: AISettings?
    @State private var form = AIConfiguration()
    @State private var key = ""
    @State private var inputRate = ""
    @State private var outputRate = ""
    @State private var busy = false
    @State private var error: String?
    @State private var feedback: String?
    @State private var confirmRemoval = false

    private enum SettingsTab: String, CaseIterable {
        case ai = "AI Provider", costs = "Costs & Workload", backup = "Backup", general = "General"
    }

    var body: some View {
        VStack(spacing: 0) {
            Picker("Settings", selection: $tab) {
                ForEach(SettingsTab.allCases, id: \.self) { Text($0.rawValue).tag($0) }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .padding(12)
            Divider()

            switch tab {
            case .ai:
                ScrollView { providerForm.padding(18) }
                    .scrollBounceBehavior(.basedOnSize)
            case .costs:
                CostSettingsView(settings: settings)
            case .backup:
                BackupSettingsView()
            case .general:
                GeneralSettingsView()
            }
        }
        .frame(minWidth: 525, minHeight: 420)
        .background(Color(nsColor: .windowBackgroundColor))
        .task { await load() }
        .onDisappear { key = "" }
        .confirmationDialog("Remove the saved API key?", isPresented: $confirmRemoval) {
            Button("Remove key and use local search", role: .destructive) { Task { await disconnect() } }
        } message: {
            Text("Shelf will switch to Local only. To reconnect, enter the API key again.")
        }
    }

    private var selectedProvider: AISettings.Provider? { settings?.providers.first { $0.id == form.provider } }

    private var providerForm: some View {
        VStack(alignment: .leading, spacing: 13) {
            if let error {
                InlineError(title: "Shelf couldn’t update AI settings", message: error,
                            retry: settings == nil ? { Task { await load() } } : nil)
            }
            if let settings {
                LabeledContent("Current model", value: settings.configured ? settings.current_model : "Local only")
                    .font(.headline)
                Text("Local indexing, search and text recognition are available without an API key.")
                    .font(.callout).foregroundStyle(.secondary)
                Divider()
                Picker("Provider", selection: Binding(get: { form.provider }, set: selectProvider)) {
                    ForEach(settings.providers) { Text($0.name).tag($0.id) }
                }
                if form.provider != "local" {
                    modelFields
                    credentialFields
                    DisclosureGroup("Pricing overrides") {
                        Text("Optional USD rates per million tokens. Use your account’s rates for a custom model or deployment.")
                            .font(.caption).foregroundStyle(.secondary)
                            .frame(maxWidth: .infinity, alignment: .leading)
                        HStack {
                            TextField("Input USD / million", text: $inputRate)
                                .accessibilityLabel("Input dollars per million tokens")
                            TextField("Output USD / million", text: $outputRate)
                                .accessibilityLabel("Output dollars per million tokens")
                        }
                        .textFieldStyle(.roundedBorder).padding(.top, 5)
                    }
                    Text("AI features may send eligible filenames, folder names, excerpts, notes, or resized images to the selected provider. Use Keep on this Mac in file details to exclude an item.")
                        .font(.caption).foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                actions
                if let feedback {
                    Label(feedback, systemImage: "checkmark.circle")
                        .font(.callout).foregroundStyle(.secondary)
                }
            } else if error == nil {
                ProgressView("Loading settings…").controlSize(.small)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    @ViewBuilder private var modelFields: some View {
        if form.provider == "azure" {
            TextField("Foundry resource name", text: $form.azure_resource)
                .textFieldStyle(.roundedBorder)
            TextField("Deployment name", text: $form.model)
                .textFieldStyle(.roundedBorder)
            Picker("Underlying model", selection: $form.pricing_model) {
                Text("Use deployment name").tag("")
                ForEach(selectedProvider?.models ?? []) { Text($0.name).tag($0.id) }
            }
            .help("Used for reference pricing. Foundry still receives your deployment name.")
        } else {
            let choices = selectedProvider?.models ?? []
            Picker("Model", selection: Binding(
                get: { choices.contains { $0.id == form.model } ? form.model : "" },
                set: { form.model = $0 }
            )) {
                ForEach(choices) { Text($0.name).tag($0.id) }
                Text("Custom model…").tag("")
            }
            if !choices.contains(where: { $0.id == form.model }) {
                TextField("Model identifier", text: $form.model).textFieldStyle(.roundedBorder)
            }
        }
    }

    @ViewBuilder private var credentialFields: some View {
        if form.provider == "azure" {
            Picker("Authentication", selection: $form.azure_auth) {
                Text("API key").tag("key")
                Text("Azure CLI").tag("cli")
            }
        }
        if form.provider == "azure" && form.azure_auth == "cli" {
            TextField("Azure resource group", text: $form.azure_group).textFieldStyle(.roundedBorder)
            Text("Uses the Azure CLI session already signed in on this Mac.")
                .font(.caption).foregroundStyle(.secondary)
        } else {
            SecureField("API key", text: $key)
                .textFieldStyle(.roundedBorder)
            Text("Keys are saved in macOS Keychain. Leave blank to reuse a saved key.")
                .font(.caption).foregroundStyle(.secondary)
        }
    }

    private var actions: some View {
        HStack {
            if settings?.configured == true,
               let active = settings?.configuration, active.azure_auth != "cli" {
                Button("Remove saved key…") { confirmRemoval = true }.disabled(busy)
            }
            Spacer()
            if busy { ProgressView().controlSize(.small) }
            if form.provider != "local" {
                Button("Test Connection") { Task { await submit(test: true) } }
                    .help("Sends one short synthetic request that may be billed")
            }
            Button("Save") { Task { await submit(test: false) } }
                .buttonStyle(.borderedProminent)
        }
        .disabled(busy)
    }

    private func selectProvider(_ id: String) {
        key = ""
        feedback = nil
        error = nil
        if let saved = settings?.configuration, saved.provider == id {
            fill(saved)
        } else {
            form = AIConfiguration()
            form.provider = id
            form.model = settings?.providers.first { $0.id == id }?.models.first?.id ?? ""
            inputRate = ""
            outputRate = ""
        }
    }

    private func fill(_ config: AIConfiguration) {
        form = config
        inputRate = config.input_price.map { String($0) } ?? ""
        outputRate = config.output_price.map { String($0) } ?? ""
    }

    private func apply(_ response: AISettings) {
        settings = response
        fill(response.configuration)
        key = ""
    }

    private func load() async {
        error = nil
        do { apply(try await API.shared.get("/api/ai", as: AISettings.self)) }
        catch { self.error = error.localizedDescription }
    }

    private func submit(test: Bool) async {
        busy = true
        error = nil
        feedback = nil
        defer { busy = false }
        do {
            if form.provider != "local" {
                form.input_price = try price(inputRate)
                form.output_price = try price(outputRate)
            }
            let payload = form.payload(key: key)
            if test {
                _ = try await API.shared.post("/api/ai/check", payload, as: OK.self)
                feedback = "Connection verified."
            } else {
                apply(try await API.shared.post("/api/ai", payload, as: AISettings.self))
                await model.poll()
                feedback = "Settings saved."
            }
        } catch { self.error = error.localizedDescription }
    }

    private func disconnect() async {
        busy = true
        defer { busy = false }
        error = nil
        do {
            apply(try await API.shared.post("/api/ai/disconnect", [:], as: AISettings.self))
            await model.poll()
            feedback = "API key removed."
        } catch { self.error = error.localizedDescription }
    }

    private func price(_ value: String) throws -> Double? {
        let text = value.trimmingCharacters(in: .whitespacesAndNewlines)
        if text.isEmpty { return nil }
        guard let number = Double(text), number.isFinite else {
            throw APIError.server("Enter an amount in USD, such as 0.50.")
        }
        return number
    }
}

private struct GeneralSettingsView: View {
    @State private var loginStatus = SMAppService.mainApp.status
    @State private var error: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Startup").font(.headline)
            if Bundle.main.object(forInfoDictionaryKey: "ShelfRepoPath") != nil {
                Text("This development build starts at login through the development installer.")
                    .font(.callout).foregroundStyle(.secondary)
                Button("Open Login Items Settings") { SMAppService.openSystemSettingsLoginItems() }
            } else {
                Toggle("Open Shelf at login", isOn: Binding(
                    get: { loginStatus == .enabled || loginStatus == .requiresApproval },
                    set: changeLogin
                ))
                if loginStatus == .requiresApproval {
                    Button("Open Login Items Settings") { SMAppService.openSystemSettingsLoginItems() }
                }
                Text("Turn this off to start Shelf manually from Applications.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Text("Description and indexing work resumes the next time Shelf runs.")
                .font(.caption).foregroundStyle(.secondary)
            if let error { InlineError(title: "Couldn’t update login settings", message: error) }
            Spacer()
        }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            loginStatus = SMAppService.mainApp.status
        }
        .padding(18).frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    private func changeLogin(_ enabled: Bool) {
        error = nil
        do {
            if enabled { try SMAppService.mainApp.register() }
            else { try SMAppService.mainApp.unregister() }
        } catch { self.error = error.localizedDescription }
        loginStatus = SMAppService.mainApp.status
    }
}
