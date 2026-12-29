import AppKit

/// The menu bar stays 16 points wide. Group larger catalogs in order and
/// display the most urgent state in each group, including the last pool.
public enum MenuBarIcon {
    static func columns(for levels: [PoolLevel]) -> [PoolLevel] {
        // Keep the menu reachable even before setup or after a settings error.
        guard !levels.isEmpty else { return [.noCurrentData] }
        guard levels.count > 3 else { return levels }
        return (0..<3).map { index in
            let group = levels[(index * levels.count / 3)..<((index + 1) * levels.count / 3)]
            if group.contains(.critical) { return .critical }
            if group.contains(.attention) { return .attention }
            if group.contains(.noCurrentData) { return .noCurrentData }
            return .normal
        }
    }

    public static func image(levels: [Pool: PoolLevel]) -> NSImage {
        let columns = columns(for: Pool.allCases.map { levels[$0] ?? .noCurrentData })
        let side = Geometry.gridSide
        let image = NSImage(size: NSSize(width: side, height: side), flipped: false) { _ in
            for (index, level) in columns.enumerated() {
                draw(level, at: index, count: columns.count)
            }
            return true
        }
        image.isTemplate = true
        return image
    }

    /// Desenha a coluna de um pool: a calha e, por cima, o degrau do nível,
    /// assente no fundo da calha.
    private static func draw(_ level: PoolLevel, at index: Int, count: Int) {
        let step = Geometry.columnWidth + Geometry.columnGap
        let x = (CGFloat(3 - count) / 2 + CGFloat(index)) * step
        let bottom = (Geometry.gridSide - Geometry.trackHeight) / 2

        Geometry.trackInk.setFill()
        column(x: x, bottom: bottom, height: Geometry.trackHeight).fill()

        guard let height = Geometry.stepHeight(for: level) else { return }
        Geometry.columnInk.setFill()
        column(x: x, bottom: bottom, height: height).fill()
    }

    private static func column(x: CGFloat, bottom: CGFloat, height: CGFloat) -> NSBezierPath {
        NSBezierPath(
            roundedRect: NSRect(x: x, y: bottom, width: Geometry.columnWidth, height: height),
            xRadius: Geometry.cornerRadius, yRadius: Geometry.cornerRadius
        )
    }

    /// As medidas do ícone, que são as de `Design`, e as suas duas tintas.
    private enum Geometry {
        static let gridSide = Measure.MenuBarIcon.gridSide
        static let columnWidth = Measure.MenuBarIcon.columnWidth
        static let columnGap = Measure.MenuBarIcon.columnGap
        static let cornerRadius = Measure.MenuBarIcon.cornerRadius
        static let trackHeight = Measure.MenuBarIcon.trackHeight

        /// Numa imagem de modelo só há preto e opacidade: a coluna é preto opaco
        /// e a calha é o valor claro da calha da coluna, preto a 30%.
        static let columnInk = NSColor.black
        static let trackInk = ColorRole.columnTrack.light.nsColor

        /// Os três degraus: cheia, a meio e reduzida a um ponto. Uma coluna
        /// apagada não tem degrau: é só a calha.
        static func stepHeight(for level: PoolLevel) -> CGFloat? {
            switch level {
            case .normal: Measure.MenuBarIcon.fullHeight
            case .attention: Measure.MenuBarIcon.halfHeight
            case .critical: Measure.MenuBarIcon.dotHeight
            case .noCurrentData: nil
            }
        }
    }
}
