import QuickLookUI
import SwiftUI

private struct FilePreview: NSViewRepresentable {
    let url: URL

    func makeNSView(context: Context) -> QLPreviewView {
        let view = QLPreviewView(frame: .zero, style: .normal)!
        view.autostarts = true
        return view
    }

    func updateNSView(_ view: QLPreviewView, context: Context) {
        if view.previewItem?.previewItemURL != url {
            view.previewItem = url as NSURL
        }
    }

    static func dismantleNSView(_ view: QLPreviewView, coordinator: ()) {
        view.close()
    }
}

extension View {
    func shelfQuickLook(_ selection: Binding<URL?>) -> some View {
        overlay {
            if let url = selection.wrappedValue {
                VStack(spacing: 0) {
                    HStack {
                        Text(url.lastPathComponent).font(.headline).lineLimit(1)
                        Spacer()
                        Button("Close") { selection.wrappedValue = nil }
                            .keyboardShortcut(.cancelAction)
                    }
                    .padding(12)
                    Divider()
                    FilePreview(url: url).frame(maxWidth: .infinity, maxHeight: .infinity)
                }
                .background(.background)
                .accessibilityElement(children: .contain)
                .accessibilityLabel("Quick Look")
            }
        }
    }
}
