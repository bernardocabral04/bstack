import AppKit
import Testing

@testable import CPAQuotasKit

@Suite("Design: os símbolos")
struct SymbolTests {
    @Test("a tabela «Símbolos» tem dezasseis símbolos")
    func theTableHasSixteenSymbols() {
        #expect(Symbol.allCases.count == 16)
    }

    @Test("cada nome é um símbolo SF que o macOS conhece", arguments: Symbol.allCases)
    func everyNameIsAKnownSFSymbol(symbol: Symbol) {
        #expect(NSImage(systemSymbolName: symbol.rawValue, accessibilityDescription: nil) != nil)
    }

    @Test("o triângulo é sempre laranja, o octógono sempre vermelho e a chave cortada laranja; os outros não têm cor de nível")
    func symbolColoursFollowTheTable() {
        let coloured: [Symbol: ColorRole] = [
            .attentionLevel: .attention,
            .criticalLevel: .critical,
            .needsReauthentication: .attention,
        ]
        for symbol in Symbol.allCases {
            #expect(symbol.colorRole == coloured[symbol, default: .noLevel], "\(symbol)")
        }
    }
}
