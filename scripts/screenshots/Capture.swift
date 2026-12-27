import AppKit
import SwiftUI

@main
struct Capture {
    @MainActor
    static func main() throws {
        NSApplication.shared.setActivationPolicy(.accessory)
        let output = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
        let fixtures = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: fixtures, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: fixtures) }
        let model = ShelfModel(initialQuery: "observatory")
        model.connection = .ready
        model.searchState = .ready
        let json = demoResults.replacingOccurrences(of: "/demo/", with: fixtures.path + "/")
        model.results = try decode(json, as: [FileHit].self)
        for result in model.results {
            try Data("%PDF-1.4\n".utf8).write(to: URL(fileURLWithPath: result.path))
        }
        model.status = try decode(demoStatus, as: Status.self)

        try capture(.search, model: model, to: output.appendingPathComponent("search.png"))
        try capture(.status, model: model, to: output.appendingPathComponent("status.png"))
    }

    @MainActor
    private static func capture(_ tab: Tab, model: ShelfModel, to url: URL) throws {
        let size = NSSize(width: 460, height: 520)
        let rect = NSRect(origin: .zero, size: size)
        let view = NSHostingView(rootView: ContentView(panel: true, initialTab: tab)
            .environmentObject(model).preferredColorScheme(.dark))
        let window = CaptureWindow(contentRect: rect, styleMask: .borderless, backing: .buffered, defer: false)
        window.appearance = NSAppearance(named: .darkAqua)
        window.isReleasedWhenClosed = false
        window.contentView = view
        NSApp.activate(ignoringOtherApps: true)
        window.makeKeyAndOrderFront(nil)
        RunLoop.main.run(until: Date(timeIntervalSinceNow: 0.25))
        view.layoutSubtreeIfNeeded()
        view.displayIfNeeded()
        defer { window.orderOut(nil) }

        guard let bitmap = NSBitmapImageRep(
            bitmapDataPlanes: nil, pixelsWide: Int(size.width * 2), pixelsHigh: Int(size.height * 2),
            bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
            bytesPerRow: 0, bitsPerPixel: 0
        ) else { throw CocoaError(.fileWriteUnknown) }
        bitmap.size = size
        view.cacheDisplay(in: rect, to: bitmap)
        guard let png = bitmap.representation(using: .png, properties: [:]) else {
            throw CocoaError(.fileWriteUnknown)
        }
        try png.write(to: url)
    }

    private static func decode<T: Decodable>(_ json: String, as type: T.Type) throws -> T {
        try JSONDecoder().decode(type, from: Data(json.utf8))
    }

    private static let demoResults = #"""
    [
      {"id": 1, "path": "/demo/Field-Guide.pdf", "name": "Field-Guide.pdf", "folder": "Research/Caldera Observatory",
       "title": "Caldera Observatory Field Guide", "kind": "document", "match_detail": "Title · observatory"},
      {"id": 2, "path": "/demo/Calibration.pdf", "name": "Calibration.pdf", "folder": "Research/Caldera Observatory",
       "title": "June Telescope Calibration Checklist", "kind": "document", "match_detail": "Your note · observatory"},
      {"id": 3, "path": "/demo/Open-Night.pdf", "name": "Open-Night.pdf", "folder": "Outreach/Events",
       "title": "Open Night — Summer Programme", "kind": "document", "match_detail": "File text · observatory"},
      {"id": 4, "path": "/demo/Finder-Charts.pdf", "name": "Finder-Charts.pdf", "folder": "Notes/Astronomy",
       "title": "Finder Charts for June", "kind": "document", "match_detail": "Description · observatory"},
      {"id": 5, "path": "/demo/Site-Map.pdf", "name": "Site-Map.pdf", "folder": "Research/Caldera Observatory",
       "title": "Site Map and Visitor Access", "kind": "document", "match_detail": "Folder · observatory"}
    ]
    """#

    private static let demoStatus = #"""
    {
      "version": "0.2.0", "paused": false, "grace_minutes": 5, "threshold": 0.7,
      "pending": [], "processing": "", "last_error": "",
      "counts": {"indexed": 1248, "inbox": 0, "summarized": 1122},
      "usage_24h": {"calls": 118, "input_tokens": 207220, "output_tokens": 29827, "cost_usd": 0.036},
      "usage_total": {"calls": 1122, "input_tokens": 2018261, "output_tokens": 517010, "cost_usd": 0.46},
      "index": {
        "scan": {"state": "ready", "checked": 1248, "total": 1248, "error": ""},
        "descriptions": {"available": true, "enabled": true, "running": true, "retrying": false,
                         "remaining": 38, "completed": 1122, "failed": 0, "kept_local": 88},
        "visuals": {"available": true, "remaining": 0, "completed": 630, "failed": 6}
      }
    }
    """#
}


private final class CaptureWindow: NSWindow {
    override var canBecomeKey: Bool { true }
}
