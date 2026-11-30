import CoreGraphics

enum ShelfMark {
    static func path(in rect: CGRect) -> CGPath {
        let mark = CGMutablePath()
        mark.addRoundedRect(in: CGRect(x: 7, y: 12, width: 86, height: 8), cornerWidth: 4, cornerHeight: 4)
        mark.addRoundedRect(in: CGRect(x: 24, y: 26, width: 20, height: 58), cornerWidth: 5, cornerHeight: 5)
        let lean = CGAffineTransform(translationX: 66, y: 26).rotated(by: -.pi / 10)
        mark.addRoundedRect(in: CGRect(x: -12, y: 0, width: 20, height: 49), cornerWidth: 5,
                            cornerHeight: 5, transform: lean)
        var scale = CGAffineTransform(translationX: rect.minX, y: rect.minY)
            .scaledBy(x: rect.width / 100, y: rect.height / 100)
        return mark.copy(using: &scale) ?? mark
    }
}
