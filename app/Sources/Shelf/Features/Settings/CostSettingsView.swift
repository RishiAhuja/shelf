import SwiftUI

struct CostSettingsView: View {
    let settings: AISettings?
    @State private var estimate: WorkloadEstimate?
    @State private var benchmark: ModelBenchmark?
    @State private var running = false
    @State private var error: String?

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                if let error {
                    InlineError(title: "Couldn’t load costs or benchmark", message: error)
                }
                if let estimate {
                    workload(estimate)
                    Divider()
                    comparison(estimate)
                    history(estimate)
                    liveBenchmark
                } else if error == nil {
                    ProgressView("Estimating workload…").controlSize(.small)
                } else {
                    Button("Retry") { Task { await load() } }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(18)
        }
        .task { await load() }
    }

    private func workload(_ estimate: WorkloadEstimate) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            Text("Indexed library").font(.headline)
            LabeledContent("Files", value: "\(estimate.files.formatted()) · \(ByteCountFormatter.string(fromByteCount: estimate.indexed_bytes, countStyle: .file))")
            LabeledContent("Excluded from AI", value: estimate.kept_local.formatted())
            LabeledContent("Local text extraction queued", value: estimate.extraction_queue.formatted())
            if estimate.queued == 0 {
                Text("No AI descriptions queued.").font(.callout).foregroundStyle(.secondary)
            } else {
                LabeledContent("AI descriptions queued", value: "\(estimate.queued.formatted()) · up to \(estimate.image_candidates.formatted()) images")
                LabeledContent("Estimated tokens", value: "\(estimate.input_tokens.formatted()) in · \(estimate.output_tokens.formatted()) out")
                LabeledContent("Estimated API cost", value: estimate.cost_usd.map(estimatedUSD) ?? "Price unavailable")
                if settings?.configured == true {
                    LabeledContent("Estimated AI processing time",
                                   value: "\(duration(estimate.seconds_low)) – \(duration(estimate.seconds_high))")
                }
                Text(estimate.timed_samples > 0
                     ? "Time estimate uses recent model timing and up to \(estimate.workers) parallel requests. Local text extraction and rate limits can add time."
                     : "Time estimate uses assumed response speeds. A measured estimate appears after this model describes files.")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
    }

    private func comparison(_ estimate: WorkloadEstimate) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            Text("Reference cost per 1,000 descriptions").font(.headline)
            Grid(alignment: .leading, horizontalSpacing: 14, verticalSpacing: 5) {
                GridRow {
                    Text("Provider and model")
                    Text("Text").gridColumnAlignment(.trailing)
                    Text("Images").gridColumnAlignment(.trailing)
                }
                .font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                ForEach(estimate.comparison) { row in
                    GridRow {
                        Link("\(providerName(row.provider)) · \(row.model)", destination: row.source)
                            .lineLimit(1)
                        Text(estimatedUSD(row.cost_per_1000_text))
                        Text(estimatedUSD(row.cost_per_1000_images))
                    }
                    .font(.caption)
                }
            }
            Text("Uses the same reference workload across models. Tokenization, provider rates, caching and output length affect your bill.")
                .font(.caption).foregroundStyle(.secondary)
        }
    }

    private func history(_ estimate: WorkloadEstimate) -> some View {
        DisclosureGroup("Recorded token usage") {
            if estimate.usage.isEmpty {
                Text("No AI calls recorded.").font(.caption).foregroundStyle(.secondary)
            } else {
                ForEach(estimate.usage) { row in
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text([providerName(row.provider), row.model, purposeName(row.purpose)]
                                .filter { !$0.isEmpty }.joined(separator: " · "))
                            Text("\(row.calls.formatted()) calls · \(row.input_tokens.formatted()) in · \(row.output_tokens.formatted()) out")
                                .foregroundStyle(.secondary)
                        }
                        Spacer()
                        Text(row.cost_usd.map(estimatedUSD) ?? "Unpriced").monospacedDigit()
                        if row.unpriced_calls > 0 && row.cost_usd != nil {
                            Text("plus \(row.unpriced_calls.formatted()) unpriced").foregroundStyle(.secondary)
                        }
                    }
                    .font(.caption).padding(.vertical, 2)
                }
            }
        }
    }

    private var liveBenchmark: some View {
        VStack(alignment: .leading, spacing: 7) {
            Divider()
            HStack {
                Text("Model benchmark").font(.headline)
                Spacer()
                if running { ProgressView().controlSize(.small) }
                Button("Run benchmark") { Task { await measure() } }
                    .disabled(running || settings?.configured != true)
            }
            Text("Sends a sample document and image supplied by Shelf. The provider may bill these two requests.")
                .font(.caption).foregroundStyle(.secondary)
            if let benchmark {
                Text(benchmark.model).font(.caption).foregroundStyle(.secondary)
                ForEach(benchmark.cases) { result in
                    LabeledContent(result.name, value: benchmarkSummary(result))
                    if let error = result.error { Text(error).font(.caption).foregroundStyle(.secondary) }
                }
            }
        }
    }

    private func benchmarkSummary(_ result: ModelBenchmark.Sample) -> String {
        let status = result.passed ? "Passed" : "Review"
        let time = result.elapsed_ms.map { "\((Double($0) / 1000).formatted(.number.precision(.fractionLength(1))))s" }
        let cost = result.cost_usd.map(estimatedUSD)
        return [status, time, cost].compactMap { $0 }.joined(separator: " · ")
    }

    private func providerName(_ id: String) -> String {
        if id == "historical" { return "Historical" }
        return settings?.providers.first { $0.id == id }?.name ?? id.capitalized
    }

    private func purposeName(_ id: String) -> String {
        [
            "context": "Text descriptions", "context_image": "Image descriptions", "classify": "Filing",
            "describe": "Legacy descriptions", "ask": "Legacy search", "search_plan": "Search planning",
            "search_rerank": "Search ranking", "connection_test": "Connection test",
            "benchmark_text": "Text benchmark", "benchmark_image": "Image benchmark",
        ][id] ?? id
    }

    private func duration(_ seconds: Int) -> String {
        Duration.seconds(seconds).formatted(.units(allowed: [.hours, .minutes, .seconds], maximumUnitCount: 2))
    }

    private func load() async {
        error = nil
        do { estimate = try await API.shared.get("/api/estimates", as: WorkloadEstimate.self) }
        catch { self.error = error.localizedDescription }
    }

    private func measure() async {
        running = true
        defer { running = false }
        error = nil
        do {
            benchmark = try await API.shared.post("/api/ai/benchmark", [:], as: ModelBenchmark.self)
            await load()
        } catch { self.error = error.localizedDescription }
    }
}
