import AppKit
import SwiftUI

final class AppDelegate: NSObject, NSApplicationDelegate {
    var model: ShelfModel?
    func applicationWillTerminate(_ notification: Notification) { model?.service.stop() }
}

@main
struct ShelfApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) var delegate
    @StateObject private var model = ShelfModel()

    var body: some Scene {
        MenuBarExtra {
            ContentView(panel: true)
                .environmentObject(model)
                .onAppear { delegate.model = model }
        } label: {
            MenuLabel(model: model, delegate: delegate)
        }
        .menuBarExtraStyle(.window)

        // The same UI in a normal window (bigger, stays open). Opened from the panel or with --window.
        Window("Shelf", id: "main") {
            ContentView(panel: false).environmentObject(model)
        }
        .defaultLaunchBehavior(.suppressed)
        .defaultSize(width: 820, height: 600)
        .windowResizability(.contentMinSize)

        Window("Shelf Settings", id: "settings") {
            ShelfSettingsView().environmentObject(model)
        }
        .defaultSize(width: 570, height: 500)
        .windowResizability(.contentMinSize)
        .defaultLaunchBehavior(.suppressed)
    }
}

struct MenuLabel: View {
    let model: ShelfModel
    let delegate: AppDelegate
    @Environment(\.openWindow) private var openWindow

    var body: some View {
        Image(nsImage: Self.icon)
            .accessibilityLabel("Shelf")
            .task {
                delegate.model = model
                model.start()
                if CommandLine.arguments.contains("--window") { openWindow(id: "main") }
            }
    }

    private static let icon: NSImage = {
        let image = NSImage(size: NSSize(width: 19, height: 19), flipped: false) { rect in
            guard let context = NSGraphicsContext.current?.cgContext else { return false }
            context.addPath(ShelfMark.path(in: rect))
            context.setFillColor(NSColor.black.cgColor)
            context.fillPath()
            return true
        }
        image.isTemplate = true
        return image
    }()
}
