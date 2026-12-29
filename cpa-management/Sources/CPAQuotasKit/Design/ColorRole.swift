import AppKit
import SwiftUI

// `Design`: o contrato de aspeto em código.
//
// O único sítio com valores literais: uma vista pede um papel e nunca escreve uma
// cor, um tamanho, o nome de um símbolo ou uma duração. Os nomes seguem as
// tabelas do `DESIGN.md`. Não há catálogo de cores, e `Design` não conhece a
// costura de nenhuma outra parte (PKG-3).

/// Um papel da tabela «Papéis», com o valor claro e o escuro. O sistema primeiro:
/// o que a tabela marca «(do sistema)» é a cor do macOS, pedida em execução, que
/// acompanha «Aumentar contraste»; só os tons que ela dá como próprios são literais.
enum ColorRole: CaseIterable, Sendable {
    /// Texto principal: números, contas, totais, estados.
    case primaryText
    /// Texto secundário: nomes de janela, reposição, marcas, rodapé, nome do pool
    /// na faixa, número de uma medição antiga.
    case secondaryText
    /// Folga: barra acima dos 20%.
    case headroom
    /// Atenção: barra e símbolo aos 20% ou menos.
    case attention
    /// Crítico: barra e símbolo aos 5% ou menos.
    case critical
    /// Sem nível: símbolos que não são de nível.
    case noLevel
    /// Medição antiga: barra de uma medição antiga.
    case oldReading
    /// Ação destrutiva: texto do botão que desativa.
    case destructiveAction
    /// Aviso destacado: fundo da caixa de aviso na janela da ação.
    case prominentWarning
    /// Calha: fundo das barras de quota.
    case track
    /// Calha da coluna: fundo da coluna do pool na faixa, como no ícone da barra.
    case columnTrack
    /// Faixa do pool: fundo da faixa.
    case poolBand
    /// Fio: acima do rodapé.
    case hairline
    /// Realce: linha que mudou numa atualização.
    case highlight

    /// O valor no modo claro.
    var light: ColorValue {
        switch self {
        case .primaryText: .system(.label)
        case .secondaryText: .fixed(.black(0.60))
        case .headroom: .fixed(ColorComponents(hex: 0x1E8E3E))
        case .attention: .fixed(ColorComponents(hex: 0xCC5D00))
        case .critical: .fixed(ColorComponents(hex: 0xE8262D))
        case .noLevel: .fixed(.black(0.50))
        case .oldReading: .fixed(.black(0.26))
        case .destructiveAction: .fixed(ColorComponents(hex: 0xC4161C))
        case .prominentWarning: .fixed(ColorComponents(hex: 0xE8262D).withOpacity(0.12))
        case .track: .fixed(.black(0.10))
        case .columnTrack: .fixed(.black(0.30))
        case .poolBand: .fixed(.black(0.055))
        case .hairline: .system(.separator)
        case .highlight: .system(.accent, opacity: Self.highlightOpacity.light)
        }
    }

    /// O valor no modo escuro.
    var dark: ColorValue {
        switch self {
        case .primaryText: .system(.label)
        case .secondaryText: .system(.secondaryLabel)
        case .headroom: .system(.green)
        case .attention: .system(.orange)
        case .critical: .system(.red)
        case .noLevel: .fixed(.white(0.55))
        case .oldReading: .fixed(.white(0.25))
        case .destructiveAction: .fixed(ColorComponents(hex: 0xFF6B66))
        case .prominentWarning: .system(.red, opacity: 0.20)
        case .track: .fixed(.white(0.14))
        case .columnTrack: .fixed(.white(0.30))
        case .poolBand: .fixed(.white(0.05))
        case .hairline: .system(.separator)
        case .highlight: .system(.accent, opacity: Self.highlightOpacity.dark)
        }
    }

    /// O valor do papel num modo, com a cor de destaque que o utilizador escolheu
    /// no macOS. Só o realce a segue: quando ela é laranja ou vermelha, o realce
    /// passa a cinzento, para nunca parecer um estado.
    /// - Parameter accent: a cor de destaque; `nil` quando não se sabe.
    func value(dark isDark: Bool, accent: ColorComponents?) -> ColorValue {
        if self == .highlight, let accent, Self.accentReadsAsState(accent) {
            return .fixed(isDark ? .white(Self.highlightOpacity.dark) : .black(Self.highlightOpacity.light))
        }
        return isDark ? dark : light
    }

    /// A opacidade do realce, em claro e em escuro: a da cor de destaque e a do
    /// cinzento que a substitui.
    private static let highlightOpacity = (light: 0.16, dark: 0.24)

    /// Se uma cor de destaque se lê como um estado do semáforo: laranja ou
    /// vermelha. Decide-se pelo tom, porque o macOS não diz o nome da cor: o
    /// vermelho e o laranja do sistema ficam entre os 350° e os 40°; o rosa
    /// (cerca de 335° a 348°) e o amarelo (cerca de 48°) ficam de fora, e o
    /// grafite não tem saturação que conte.
    static func accentReadsAsState(_ accent: ColorComponents) -> Bool {
        let high = max(accent.red, accent.green, accent.blue)
        let low = min(accent.red, accent.green, accent.blue)
        let chroma = high - low
        guard high > 0, chroma / high >= AccentHue.minimumSaturation else { return false }
        var hue: Double
        if high == accent.red {
            hue = (accent.green - accent.blue) / chroma
        } else if high == accent.green {
            hue = 2 + (accent.blue - accent.red) / chroma
        } else {
            hue = 4 + (accent.red - accent.green) / chroma
        }
        hue = (hue * 60).truncatingRemainder(dividingBy: 360)
        if hue < 0 { hue += 360 }
        return hue >= AccentHue.redFrom || hue <= AccentHue.orangeUntil
    }

    /// Os tons, em graus, entre os quais uma cor de destaque é vermelha ou laranja.
    private enum AccentHue {
        static let redFrom: Double = 350
        static let orangeUntil: Double = 40
        static let minimumSaturation: Double = 0.25
    }

    /// A cor do papel, que acompanha o modo claro ou escuro de quem a desenha.
    var color: Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            let isDark = appearance.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua
            // Uma cor do sistema com opacidade própria resolve-se no momento em que
            // se pede: pede-se já no aspeto de quem desenha, que traz também
            // «Aumentar contraste».
            var resolved = NSColor.clear
            appearance.performAsCurrentDrawingAppearance {
                // Só o realce quer saber da cor de destaque.
                let accent = self == .highlight ? SystemColor.accent.components : nil
                resolved = value(dark: isDark, accent: accent).nsColor
            }
            return resolved
        })
    }
}

/// O valor de um papel num dos modos.
enum ColorValue: Equatable, Sendable {
    /// Um valor declarado aqui, em sRGB.
    case fixed(ColorComponents)
    /// Uma cor do macOS, pedida em execução; com a opacidade do papel, quando a tem.
    case system(SystemColor, opacity: Double? = nil)

    /// As componentes de um valor declarado; `nil` no que o sistema dá em execução.
    var components: ColorComponents? {
        if case .fixed(let components) = self { components } else { nil }
    }

    /// A cor do AppKit. Uma cor do sistema resolve-se no aspeto de quem a desenha.
    var nsColor: NSColor {
        switch self {
        case .fixed(let value):
            NSColor(srgbRed: value.red, green: value.green, blue: value.blue, alpha: value.opacity)
        case .system(let color, let opacity):
            if let opacity { color.nsColor.withAlphaComponent(opacity) } else { color.nsColor }
        }
    }
}

/// As cores do macOS que o contrato de aspeto usa. O amarelo do sistema não está
/// aqui: não se usa.
enum SystemColor: Sendable {
    /// O texto principal do sistema.
    case label
    /// O texto secundário do sistema.
    case secondaryLabel
    case green
    case orange
    case red
    /// O separador do sistema.
    case separator
    /// A cor de destaque do macOS: serve o realce, nunca um estado.
    case accent

    /// As componentes que o macOS dá à cor, em sRGB, no aspeto de quem desenha.
    fileprivate var components: ColorComponents? {
        guard let color = nsColor.usingColorSpace(.sRGB) else { return nil }
        return ColorComponents(
            red: color.redComponent, green: color.greenComponent, blue: color.blueComponent,
            opacity: color.alphaComponent)
    }

    fileprivate var nsColor: NSColor {
        switch self {
        case .label: .labelColor
        case .secondaryLabel: .secondaryLabelColor
        case .green: .systemGreen
        case .orange: .systemOrange
        case .red: .systemRed
        case .separator: .separatorColor
        case .accent: .controlAccentColor
        }
    }
}

/// Uma cor em sRGB, com as componentes e a opacidade entre 0 e 1.
struct ColorComponents: Equatable, Sendable {
    let red: Double
    let green: Double
    let blue: Double
    let opacity: Double

    init(red: Double, green: Double, blue: Double, opacity: Double = 1) {
        self.red = red
        self.green = green
        self.blue = blue
        self.opacity = opacity
    }

    /// Uma cor opaca escrita como no contrato de aspeto: `0x1E8E3E`.
    init(hex: UInt32) {
        self.init(
            red: Double((hex >> 16) & 0xFF) / 255,
            green: Double((hex >> 8) & 0xFF) / 255,
            blue: Double(hex & 0xFF) / 255
        )
    }

    static func black(_ opacity: Double) -> ColorComponents {
        ColorComponents(red: 0, green: 0, blue: 0, opacity: opacity)
    }

    static func white(_ opacity: Double) -> ColorComponents {
        ColorComponents(red: 1, green: 1, blue: 1, opacity: opacity)
    }

    func withOpacity(_ opacity: Double) -> ColorComponents {
        ColorComponents(red: red, green: green, blue: blue, opacity: opacity)
    }
}
