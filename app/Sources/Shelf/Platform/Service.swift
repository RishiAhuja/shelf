import AppKit
import Foundation
import UserNotifications

/// Starts the Python service as a child of this app (so macOS attributes its Downloads access to Shelf)
/// and restarts it if it ever stops.
final class ServiceSupervisor {
    private var process: Process?
    private var stopping = false
    private(set) var lastExit: String = ""

    private var developmentRepo: URL? {
        (Bundle.main.object(forInfoDictionaryKey: "ShelfRepoPath") as? String)
            .map { URL(fileURLWithPath: $0, isDirectory: true) }
    }

    private var bundledDaemon: URL? {
        Bundle.main.bundleURL.appendingPathComponent("Contents/Helpers/ShelfRuntime.app/Contents/MacOS/ShelfRuntime")
    }

    func start() {
        stopping = false
        launch()
    }

    private func launch() {
        guard !stopping else { return }
        let p = Process()
        if let developmentRepo {
            p.executableURL = developmentRepo.appendingPathComponent(".venv/bin/python")
            p.arguments = ["-m", "shelfd", "run"]
            p.currentDirectoryURL = developmentRepo
        } else {
            guard let bundledDaemon, FileManager.default.isExecutableFile(atPath: bundledDaemon.path) else {
                lastExit = "Shelf’s embedded service is missing. Reinstall the app from its disk image."
                return
            }
            p.executableURL = bundledDaemon
            p.arguments = ["run"]
            p.currentDirectoryURL = FileManager.default.homeDirectoryForCurrentUser
        }
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        env["PYTHONUNBUFFERED"] = "1"
        env["SHELF_SUPERVISED"] = "1"
        if let bin = Bundle.main.url(forAuxiliaryExecutable: "ShelfVision") {
            env["SHELF_VISION_BIN"] = bin.path
        }
        p.environment = env
        let logs = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/Shelf")
        try? FileManager.default.createDirectory(at: logs, withIntermediateDirectories: true)
        let errURL = logs.appendingPathComponent("shelfd.stderr.log")
        if !FileManager.default.fileExists(atPath: errURL.path) {
            FileManager.default.createFile(atPath: errURL.path, contents: nil)
        }
        if let h = try? FileHandle(forWritingTo: errURL) { h.seekToEndOfFile(); p.standardError = h; p.standardOutput = h }
        p.terminationHandler = { [weak self] proc in
            guard let self else { return }
            self.lastExit = "service exited (\(proc.terminationStatus))"
            if !self.stopping {
                DispatchQueue.main.asyncAfter(deadline: .now() + 3) { self.launch() }
            }
        }
        do {
            try p.run()
            process = p
        } catch {
            lastExit = "could not start service: \(error.localizedDescription)"
            DispatchQueue.main.asyncAfter(deadline: .now() + 10) { self.launch() }
        }
    }

    func stop() {
        stopping = true
        process?.terminate()
    }

    func restart() {
        process?.terminate()   // the termination handler relaunches it
    }
}

/// Posts a notification whenever the service files something, with Open / Show in Finder actions.
final class Notifier: NSObject, UNUserNotificationCenterDelegate {
    static let shared = Notifier()
    private var useCenter = true

    func setup() {
        let c = UNUserNotificationCenter.current()
        c.delegate = self
        let open = UNNotificationAction(identifier: "open", title: "Open", options: [.foreground])
        let reveal = UNNotificationAction(identifier: "reveal", title: "Show in Finder", options: [.foreground])
        c.setNotificationCategories([UNNotificationCategory(identifier: "filed", actions: [open, reveal],
                                                            intentIdentifiers: [])])
        c.requestAuthorization(options: [.alert, .sound]) { granted, _ in self.useCenter = granted }
    }

    func post(title: String, body: String, path: String?) {
        if useCenter {
            let content = UNMutableNotificationContent()
            content.title = title
            content.body = body
            content.categoryIdentifier = "filed"
            if let path { content.userInfo = ["path": path] }
            UNUserNotificationCenter.current().add(
                UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil))
        } else {
            let esc = { (s: String) in s.replacingOccurrences(of: "\\", with: "\\\\").replacingOccurrences(of: "\"", with: "'") }
            NSAppleScript(source: "display notification \"\(esc(body))\" with title \"\(esc(title))\"")?
                .executeAndReturnError(nil)
        }
    }

    func userNotificationCenter(_ c: UNUserNotificationCenter, didReceive r: UNNotificationResponse,
                                withCompletionHandler done: @escaping () -> Void) {
        if let path = r.notification.request.content.userInfo["path"] as? String {
            if r.actionIdentifier == "reveal" {
                NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)])
            } else {
                NSWorkspace.shared.open(URL(fileURLWithPath: path))
            }
        }
        done()
    }

    func userNotificationCenter(_ c: UNUserNotificationCenter, willPresent n: UNNotification,
                                withCompletionHandler done: @escaping (UNNotificationPresentationOptions) -> Void) {
        done([.banner, .list])
    }
}
