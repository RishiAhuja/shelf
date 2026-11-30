import AppKit
import Foundation
import ImageIO
import PDFKit
import UniformTypeIdentifiers
import Vision

struct Analysis: Encodable {
    var text = ""
    var labels: [String] = []
    var captured: String?
    var latitude: Double?
    var longitude: Double?
}

enum AnalysisError: Error { case invalidArguments, unreadableFile, encodingFailed }

func thumbnail(_ source: CGImageSource, size: Int) -> CGImage? {
    CGImageSourceCreateThumbnailAtIndex(source, 0, [
        kCGImageSourceCreateThumbnailFromImageAlways: true,
        kCGImageSourceCreateThumbnailWithTransform: true,
        kCGImageSourceThumbnailMaxPixelSize: size,
    ] as CFDictionary)
}

func analyze(_ image: CGImage, classify: Bool) throws -> (String, [String]) {
    let handler = VNImageRequestHandler(cgImage: image, options: [:])
    let recognition = VNRecognizeTextRequest()
    recognition.recognitionLevel = .accurate
    recognition.automaticallyDetectsLanguage = true
    try handler.perform([recognition])
    let text = (recognition.results ?? []).compactMap { $0.topCandidates(1).first?.string }.joined(separator: "\n")
    guard classify else { return (text, []) }
    let classification = VNClassifyImageRequest()
    try? handler.perform([classification])
    let labels = (classification.results ?? [])
        .filter { $0.confidence >= 0.22 }
        .prefix(5)
        .map { $0.identifier.replacingOccurrences(of: "_", with: " ") }
    return (text, labels)
}

func coordinate(_ gps: [String: Any], value: CFString, direction: CFString) -> Double? {
    guard let raw = gps[value as String] as? NSNumber else { return nil }
    let reference = gps[direction as String] as? String
    return reference == "S" || reference == "W" ? -abs(raw.doubleValue) : raw.doubleValue
}

func inspectImage(_ source: CGImageSource, metadataOnly: Bool) throws -> Analysis {
    let properties = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [String: Any] ?? [:]
    let exif = properties[kCGImagePropertyExifDictionary as String] as? [String: Any] ?? [:]
    let tiff = properties[kCGImagePropertyTIFFDictionary as String] as? [String: Any] ?? [:]
    let gps = properties[kCGImagePropertyGPSDictionary as String] as? [String: Any] ?? [:]
    var result = Analysis(
        captured: exif[kCGImagePropertyExifDateTimeOriginal as String] as? String
            ?? tiff[kCGImagePropertyTIFFDateTime as String] as? String,
        latitude: coordinate(gps, value: kCGImagePropertyGPSLatitude, direction: kCGImagePropertyGPSLatitudeRef),
        longitude: coordinate(gps, value: kCGImagePropertyGPSLongitude, direction: kCGImagePropertyGPSLongitudeRef)
    )
    if !metadataOnly {
        guard let image = thumbnail(source, size: 2304) else { throw AnalysisError.unreadableFile }
        (result.text, result.labels) = try analyze(image, classify: true)
        result.text = String(result.text.prefix(6000))
    }
    return result
}

struct PDFText: Encodable {
    let text: String
    let pages: Int
    let title: String
}

func embeddedPDFText(_ url: URL) throws -> PDFText {
    guard let document = PDFDocument(url: url), !document.isLocked else {
        throw AnalysisError.unreadableFile
    }
    let text = (0..<min(document.pageCount, 3)).compactMap { document.page(at: $0)?.string }.joined(separator: "\n")
    return PDFText(
        text: String(text.prefix(6000)), pages: document.pageCount,
        title: document.documentAttributes?[PDFDocumentAttribute.titleAttribute] as? String ?? ""
    )
}

func scanPDF(_ url: URL) throws -> Analysis {
    guard let doc = PDFDocument(url: url), !doc.isLocked, doc.pageCount > 0 else {
        throw AnalysisError.unreadableFile
    }
    var parts: [String] = []
    for i in 0..<min(doc.pageCount, 3) {
        guard let page = doc.page(at: i) else { continue }
        if let embedded = page.string, embedded.trimmingCharacters(in: .whitespacesAndNewlines).count > 80 {
            parts.append(embedded)
            continue
        }
        let image = page.thumbnail(of: CGSize(width: 2100, height: 2100), for: .cropBox)
        if let bitmap = image.cgImage(forProposedRect: nil, context: nil, hints: nil) {
            parts.append(try analyze(bitmap, classify: false).0)
        }
    }
    return Analysis(text: String(parts.joined(separator: "\n").prefix(6000)))
}

func makeJPEG(_ source: CGImageSource) throws -> Data {
    guard let image = thumbnail(source, size: 1568) else { throw AnalysisError.unreadableFile }
    // Export the rendered pixels into a new JPEG so EXIF and GPS do not go with it.
    let data = NSMutableData()
    guard let dest = CGImageDestinationCreateWithData(data, UTType.jpeg.identifier as CFString, 1, nil) else {
        throw AnalysisError.encodingFailed
    }
    CGImageDestinationAddImage(dest, image, [kCGImageDestinationLossyCompressionQuality: 0.84] as CFDictionary)
    guard CGImageDestinationFinalize(dest) else { throw AnalysisError.encodingFailed }
    return data as Data
}

do {
    let args = CommandLine.arguments
    guard args.count == 3 else { throw AnalysisError.invalidArguments }
    let url = URL(fileURLWithPath: args[2])
    let result: Data
    if args[1] == "pdf" {
        result = try JSONEncoder().encode(scanPDF(url))
    } else if args[1] == "pdf-text" {
        result = try JSONEncoder().encode(embeddedPDFText(url))
    } else {
        guard let source = CGImageSourceCreateWithURL(url as CFURL, nil) else { throw AnalysisError.unreadableFile }
        if args[1] == "jpeg" {
            result = try makeJPEG(source)
        } else {
            result = try JSONEncoder().encode(inspectImage(source, metadataOnly: args[1] == "metadata"))
        }
    }
    FileHandle.standardOutput.write(result)
} catch {
    FileHandle.standardError.write(Data("\(error)\n".utf8))
    exit(EXIT_FAILURE)
}
