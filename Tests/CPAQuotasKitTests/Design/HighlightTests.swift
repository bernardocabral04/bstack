import Testing

@testable import CPAQuotasKit

// O realce usa a cor de destaque do macOS, que nunca diz um estado: quando o
// utilizador a põe em laranja ou vermelho, o realce passa a cinzento. As cores
// são as que o macOS 27 dá, lidas na sala 06, e as cores de destaque do sistema.

@Suite("Design: o realce das linhas que mudaram")
struct HighlightTests {
    @Test(
        "Uma cor de destaque laranja ou vermelha lê-se como um estado",
        arguments: [0xFF8D28, 0xFF9230, 0xFF9500, 0xFF383C, 0xFF4245, 0xFF3B30, 0xE0383E, 0xF7821B] as [UInt32])
    func orangeAndRedReadAsAState(hex: UInt32) {
        #expect(ColorRole.accentReadsAsState(ColorComponents(hex: hex)))
    }

    @Test(
        "As outras cores de destaque não: azul, roxo, rosa, amarelo, verde e grafite",
        arguments: [0x007AFF, 0x0A84FF, 0xAF52DE, 0x953D96, 0xFF2D55, 0xF74F9E, 0xFFCC00, 0xFFD600, 0x34C759, 0x62BA46, 0x8E8E93, 0x989898] as [UInt32])
    func otherAccentsDoNot(hex: UInt32) {
        #expect(!ColorRole.accentReadsAsState(ColorComponents(hex: hex)))
    }

    @Test("Com uma cor de destaque que não diz um estado, o realce é essa cor a 16% e a 24%")
    func highlightIsTheAccentColour() {
        let blue = ColorComponents(hex: 0x007AFF)
        #expect(ColorRole.highlight.value(dark: false, accent: blue) == .system(.accent, opacity: 0.16))
        #expect(ColorRole.highlight.value(dark: true, accent: blue) == .system(.accent, opacity: 0.24))
        #expect(ColorRole.highlight.value(dark: false, accent: nil) == .system(.accent, opacity: 0.16))
    }

    @Test("Com a cor de destaque laranja ou vermelha, o realce passa a cinzento: preto a 16%, branco a 24%")
    func highlightTurnsGrey() {
        let orange = ColorComponents(hex: 0xFF8D28)
        let red = ColorComponents(hex: 0xFF4245)
        #expect(ColorRole.highlight.value(dark: false, accent: orange) == .fixed(.black(0.16)))
        #expect(ColorRole.highlight.value(dark: true, accent: orange) == .fixed(.white(0.24)))
        #expect(ColorRole.highlight.value(dark: false, accent: red) == .fixed(.black(0.16)))
        #expect(ColorRole.highlight.value(dark: true, accent: red) == .fixed(.white(0.24)))
    }

    @Test("A cor de destaque só muda o realce: os outros papéis ficam como a tabela os dá")
    func onlyTheHighlightFollowsTheAccent() {
        let red = ColorComponents(hex: 0xFF4245)
        for role in ColorRole.allCases where role != .highlight {
            #expect(role.value(dark: false, accent: red) == role.light)
            #expect(role.value(dark: true, accent: red) == role.dark)
        }
    }
}
