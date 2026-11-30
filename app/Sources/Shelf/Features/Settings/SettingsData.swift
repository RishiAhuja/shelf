import Foundation

struct AIConfiguration: Decodable, Equatable {
    var provider = "local"
    var model = ""
    var azure_resource = ""
    var azure_group = ""
    var azure_auth = "key"
    var pricing_model = ""
    var input_price: Double?
    var output_price: Double?

    func payload(key: String) -> [String: Any] {
        var body: [String: Any] = [
            "provider": provider, "model": model, "azure_resource": azure_resource,
            "azure_group": azure_group, "azure_auth": azure_auth, "pricing_model": pricing_model,
            "api_key": key,
        ]
        if let input_price { body["input_price"] = input_price }
        if let output_price { body["output_price"] = output_price }
        return body
    }
}

struct AISettings: Decodable {
    struct Provider: Decodable, Identifiable {
        struct Model: Decodable, Identifiable {
            let id: String
            let name: String
        }

        let id: String
        let name: String
        let models: [Model]
    }

    let configuration: AIConfiguration
    let current_model: String
    let configured: Bool
    let providers: [Provider]
    let rates: [Double]?
}

struct WorkloadEstimate: Decodable {
    struct Rates: Decodable, Identifiable {
        let provider: String
        let model: String
        let cost_per_1000_text: Double
        let cost_per_1000_images: Double
        let source: URL
        var id: String { provider + model }
    }

    struct History: Decodable, Identifiable {
        let provider: String
        let model: String
        let purpose: String
        let calls: Int
        let input_tokens: Int
        let output_tokens: Int
        let cost_usd: Double?
        let unpriced_calls: Int
        let average_ms: Double?
        var id: String { provider + model + purpose }
    }

    let files: Int
    let indexed_bytes: Int64
    let queued: Int
    let image_candidates: Int
    let kept_local: Int
    let extraction_queue: Int
    let input_tokens: Int
    let output_tokens: Int
    let cost_usd: Double?
    let seconds_low: Int
    let seconds_high: Int
    let timed_samples: Int
    let workers: Int
    let usage: [History]
    let comparison: [Rates]
}

struct ModelBenchmark: Decodable {
    struct Sample: Decodable, Identifiable {
        let name: String
        let input_tokens: Int
        let output_tokens: Int
        let elapsed_ms: Int?
        let cost_usd: Double?
        let passed: Bool
        let error: String?
        var id: String { name }
    }

    let provider: String
    let model: String
    let cases: [Sample]
}

func estimatedUSD(_ value: Double) -> String {
    value.formatted(.currency(code: "USD").precision(.fractionLength(2...6)))
}
