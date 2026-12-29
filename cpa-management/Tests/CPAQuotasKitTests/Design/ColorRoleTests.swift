import AppKit
import Testing

@testable import CPAQuotasKit

// Os papéis de cor conferem-se pela tabela «Contraste» do contrato de aspeto:
// o contraste WCAG 2 de cada papel sobre as duas superfícies de referência de
// cada modo, calculado aqui. Um tom próprio tem de dar o número da tabela; uma
// cor do sistema resolve-se neste Mac e tem de chegar ao mínimo.

private struct Surface {
    let red: Double, green: Double, blue: Double

    init(hex: UInt32) {
        red = Double((hex >> 16) & 0xFF) / 255
        green = Double((hex >> 8) & 0xFF) / 255
        blue = Double(hex & 0xFF) / 255
    }

    /// A superfície que fica quando uma cor com opacidade pousa sobre outra.
    init(_ color: ColorComponents, over surface: Surface) {
        let alpha = color.opacity
        red = color.red * alpha + surface.red * (1 - alpha)
        green = color.green * alpha + surface.green * (1 - alpha)
        blue = color.blue * alpha + surface.blue * (1 - alpha)
    }
}

private func channel(_ value: Double) -> Double {
    value <= 0.03928 ? value / 12.92 : pow((value + 0.055) / 1.055, 2.4)
}

private func luminance(red: Double, green: Double, blue: Double) -> Double {
    0.2126 * channel(red) + 0.7152 * channel(green) + 0.0722 * channel(blue)
}

/// O contraste de uma cor, com a sua opacidade, pousada sobre uma superfície opaca.
private func contrast(of color: ColorComponents, over surface: Surface) -> Double {
    let alpha = color.opacity
    let over = luminance(
        red: color.red * alpha + surface.red * (1 - alpha),
        green: color.green * alpha + surface.green * (1 - alpha),
        blue: color.blue * alpha + surface.blue * (1 - alpha)
    )
    let under = luminance(red: surface.red, green: surface.green, blue: surface.blue)
    return (max(over, under) + 0.05) / (min(over, under) + 0.05)
}

private func rounded(_ value: Double) -> Double { (value * 100).rounded() / 100 }

/// As componentes de um valor num modo: as declaradas, ou as que o macOS dá
/// neste Mac a uma cor do sistema.
private func components(of value: ColorValue, in appearance: NSAppearance.Name) throws -> ColorComponents {
    if let declared = value.components { return declared }
    var resolved: NSColor?
    try #require(NSAppearance(named: appearance)).performAsCurrentDrawingAppearance {
        resolved = value.nsColor.usingColorSpace(.sRGB)
    }
    let color = try #require(resolved)
    return ColorComponents(
        red: color.redComponent, green: color.greenComponent, blue: color.blueComponent,
        opacity: color.alphaComponent
    )
}

/// Confere um modo de uma linha: o número da tabela num tom próprio, o mínimo
/// numa cor do sistema.
private func expectContrast(
    of value: ColorValue, in appearance: NSAppearance.Name, over surfaces: (UInt32, UInt32),
    table: (Double, Double), minimum: Double
) throws {
    let color = try components(of: value, in: appearance)
    let measured = (
        contrast(of: color, over: Surface(hex: surfaces.0)),
        contrast(of: color, over: Surface(hex: surfaces.1))
    )
    if value.components != nil {
        #expect(rounded(measured.0) == table.0)
        #expect(rounded(measured.1) == table.1)
    }
    #expect(measured.0 >= minimum)
    #expect(measured.1 >= minimum)
}

/// Uma linha da tabela «Contraste»: claro sobre `#FFFFFF` e `#ECECEC`, escuro
/// sobre `#1E1E1E` e `#323232`.
private struct ContrastRow: CustomTestStringConvertible {
    let role: ColorRole
    let minimum: Double
    let light: (Double, Double)
    let dark: (Double, Double)

    var testDescription: String { "\(role)" }
}

private let contrastTable: [ContrastRow] = [
    ContrastRow(role: .primaryText, minimum: 4.5, light: (15.08, 13.24), dark: (12.30, 9.74)),
    ContrastRow(role: .secondaryText, minimum: 4.5, light: (5.74, 5.46), dark: (5.91, 5.07)),
    ContrastRow(role: .headroom, minimum: 3, light: (4.21, 3.56), dark: (8.25, 6.34)),
    ContrastRow(role: .attention, minimum: 3, light: (4.09, 3.46), dark: (7.47, 5.74)),
    ContrastRow(role: .critical, minimum: 3, light: (4.42, 3.75), dark: (4.86, 3.73)),
    ContrastRow(role: .noLevel, minimum: 3, light: (3.98, 3.84), dark: (5.91, 5.07)),
    ContrastRow(role: .destructiveAction, minimum: 4.5, light: (6.04, 5.11), dark: (5.99, 4.61)),
]

/// O que se desenha sobre a faixa do pool: o nome do pool em texto secundário,
/// o estado em texto principal, os símbolos de nível e a coluna do pool na cor
/// do semáforo. Os números são os da tabela «Contraste», nas linhas da faixa:
/// a faixa pousada sobre as duas superfícies de referência de cada modo.
private let bandContrastTable: [ContrastRow] = [
    ContrastRow(role: .primaryText, minimum: 4.5, light: (13.72, 12.02), dark: (10.87, 8.47)),
    ContrastRow(role: .secondaryText, minimum: 4.5, light: (5.53, 5.24), dark: (5.47, 4.59)),
    ContrastRow(role: .headroom, minimum: 3, light: (3.72, 3.16), dark: (7.17, 5.44)),
    ContrastRow(role: .attention, minimum: 3, light: (3.62, 3.07), dark: (6.49, 4.92)),
    ContrastRow(role: .critical, minimum: 3, light: (3.92, 3.32), dark: (4.22, 3.20)),
]

/// Confere um modo de uma linha sobre a faixa do pool.
private func expectContrastOnBand(
    of value: ColorValue, band: ColorValue, in appearance: NSAppearance.Name, over surfaces: (UInt32, UInt32),
    table: (Double, Double), minimum: Double
) throws {
    let color = try components(of: value, in: appearance)
    let tint = try #require(band.components)
    let measured = (
        contrast(of: color, over: Surface(tint, over: Surface(hex: surfaces.0))),
        contrast(of: color, over: Surface(tint, over: Surface(hex: surfaces.1)))
    )
    if value.components != nil {
        #expect(rounded(measured.0) == table.0)
        #expect(rounded(measured.1) == table.1)
    }
    #expect(measured.0 >= minimum)
    #expect(measured.1 >= minimum)
}

@Suite("Design: os papéis de cor")
struct ColorRoleTests {
    @Test("sobre a faixa do pool, cada papel que lá se desenha cumpre o mínimo, no pior caso incluído", arguments: bandContrastTable)
    fileprivate func contrastOnThePoolBand(row: ContrastRow) throws {
        try expectContrastOnBand(
            of: row.role.light, band: ColorRole.poolBand.light, in: .aqua, over: (0xFFFFFF, 0xECECEC),
            table: row.light, minimum: row.minimum)
        try expectContrastOnBand(
            of: row.role.dark, band: ColorRole.poolBand.dark, in: .darkAqua, over: (0x1E1E1E, 0x323232),
            table: row.dark, minimum: row.minimum)

        for value in [row.light.0, row.light.1, row.dark.0, row.dark.1] {
            #expect(value >= row.minimum)
        }
    }

    @Test("a faixa do pool é preto a 5,5% no claro e branco a 5% no escuro")
    func poolBandTint() {
        #expect(ColorRole.poolBand.light == .fixed(.black(0.055)))
        #expect(ColorRole.poolBand.dark == .fixed(.white(0.05)))
    }

    @Test("cada papel dá o contraste que a tabela «Contraste» escreve", arguments: contrastTable)
    fileprivate func contrastMatchesTheVisualContract(row: ContrastRow) throws {
        try expectContrast(
            of: row.role.light, in: .aqua, over: (0xFFFFFF, 0xECECEC),
            table: row.light, minimum: row.minimum)
        try expectContrast(
            of: row.role.dark, in: .darkAqua, over: (0x1E1E1E, 0x323232),
            table: row.dark, minimum: row.minimum)

        for value in [row.light.0, row.light.1, row.dark.0, row.dark.1] {
            #expect(value >= row.minimum)
        }
    }

    @Test("a tabela «Papéis» tem catorze papéis, cada um com o valor claro e o escuro")
    func everyRoleOfTheTableIsDeclared() {
        #expect(ColorRole.allCases.count == 14)
    }

    @Test("o que a tabela «Papéis» marca como do sistema é a cor do macOS, e só isso")
    func systemRolesAreTheOnesTheTableMarks() {
        // O texto principal nos dois modos; o texto secundário e as três cores de
        // estado só no escuro; o fio e o realce nos dois. O aviso destacado é o
        // crítico com outra opacidade, por isso segue-o.
        let systemInLight: Set<ColorRole> = [.primaryText, .hairline, .highlight]
        let systemInDark: Set<ColorRole> = [
            .primaryText, .secondaryText, .headroom, .attention, .critical,
            .prominentWarning, .hairline, .highlight,
        ]
        #expect(Set(ColorRole.allCases.filter { $0.light.components == nil }) == systemInLight)
        #expect(Set(ColorRole.allCases.filter { $0.dark.components == nil }) == systemInDark)
    }

    @Test("os papéis do sistema são o texto, as cores de estado, o separador e o destaque do macOS")
    func systemRolesNameTheRightSystemColour() {
        #expect(ColorRole.primaryText.light == .system(.label))
        #expect(ColorRole.primaryText.dark == .system(.label))
        #expect(ColorRole.secondaryText.dark == .system(.secondaryLabel))
        #expect(ColorRole.headroom.dark == .system(.green))
        #expect(ColorRole.attention.dark == .system(.orange))
        #expect(ColorRole.critical.dark == .system(.red))
        #expect(ColorRole.hairline.light == .system(.separator))
        #expect(ColorRole.hairline.dark == .system(.separator))
        #expect(ColorRole.highlight.light == .system(.accent, opacity: 0.16))
        #expect(ColorRole.highlight.dark == .system(.accent, opacity: 0.24))
    }

    @Test("o aviso destacado é o crítico a 12% no claro e a 20% no escuro")
    func prominentWarningIsCriticalAtLowOpacity() throws {
        let criticalLight = try #require(ColorRole.critical.light.components)
        #expect(ColorRole.prominentWarning.light == .fixed(criticalLight.withOpacity(0.12)))
        #expect(ColorRole.prominentWarning.dark == .system(.red, opacity: 0.20))
    }
}
