// Run from the repository root:
// swiftc app/Sources/Shelf/ShelfMark.swift app/Icon/make_icon.swift -o /tmp/shelf-make-icon
// /tmp/shelf-make-icon app/Icon/icon_1024.png
import AppKit

@main
struct MakeIcon {
    static func main() throws {
        let out = CommandLine.arguments.dropFirst().first ?? "app/Icon/icon_1024.png"
        let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: 1024, pixelsHigh: 1024,
                                      bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true,
                                      isPlanar: false, colorSpaceName: .deviceRGB,
                                      bytesPerRow: 0, bitsPerPixel: 0)!
        let graphics = NSGraphicsContext(bitmapImageRep: bitmap)!
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = graphics
        let ctx = graphics.cgContext
        ctx.clear(CGRect(x: 0, y: 0, width: 1024, height: 1024))
        let tile = CGRect(x: 100, y: 100, width: 824, height: 824)
        let silhouette = CGPath(roundedRect: tile, cornerWidth: 186, cornerHeight: 186, transform: nil)

        ctx.saveGState()
        ctx.setShadow(offset: CGSize(width: 0, height: -12), blur: 28, color: color(0x000000, alpha: 0.27))
        ctx.addPath(silhouette)
        ctx.setFillColor(color(0x171E2F))
        ctx.fillPath()
        ctx.restoreGState()

        ctx.saveGState()
        ctx.addPath(silhouette)
        ctx.clip()
        let finish = CGGradient(colorsSpace: CGColorSpace(name: CGColorSpace.sRGB),
                                colors: [color(0x3B506C), color(0x242F45), color(0x151B2A)] as CFArray,
                                locations: [0, 0.55, 1])!
        ctx.drawLinearGradient(finish, start: CGPoint(x: 300, y: 924), end: CGPoint(x: 720, y: 100),
                               options: [.drawsBeforeStartLocation, .drawsAfterEndLocation])
        ctx.restoreGState()

        ctx.addPath(silhouette)
        ctx.setLineWidth(2)
        ctx.setStrokeColor(color(0xFFFFFF, alpha: 0.19))
        ctx.strokePath()

        ctx.addPath(ShelfMark.path(in: CGRect(x: 243, y: 254, width: 538, height: 538)))
        ctx.setFillColor(color(0xF3F6FA))
        ctx.fillPath()
        NSGraphicsContext.restoreGraphicsState()
        try bitmap.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: out))
    }

    static func color(_ hex: UInt32, alpha: CGFloat = 1) -> CGColor {
        CGColor(srgbRed: CGFloat((hex >> 16) & 255) / 255,
                green: CGFloat((hex >> 8) & 255) / 255,
                blue: CGFloat(hex & 255) / 255,
                alpha: alpha)
    }
}
