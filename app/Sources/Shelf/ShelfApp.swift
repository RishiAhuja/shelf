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
            ContentView()
                .environmentObject(model)
                .onAppear { delegate.model = model }
        } label: {
            MenuLabel(model: model, delegate: delegate)
        }
        .menuBarExtraStyle(.window)

        // The same UI in a normal window (bigger, stays open). Opened from the panel or with --window.
        Window("Shelf", id: "main") {
            ContentView().environmentObject(model)
        }
        .defaultLaunchBehavior(.suppressed)
        .windowResizability(.contentSize)
    }
}

struct MenuLabel: View {
    @ObservedObject var model: ShelfModel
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
