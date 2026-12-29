import Testing

@testable import CPAQuotasKit

// Cada símbolo tem um equivalente em texto para o VoiceOver. Onde o estado já
// está escrito ao lado do símbolo, é esse texto que se lê; os símbolos que
// aparecem sem texto ao lado levam as suas palavras, num só sítio.

@Suite("Design: o que o VoiceOver lê de um símbolo")
struct SpokenSymbolTests {
    @Test("Os símbolos que aparecem sem texto ao lado têm palavras")
    func symbolsThatStandAloneHaveWords() {
        #expect(Symbol.attentionLevel.spokenText == "attention")
        #expect(Symbol.criticalLevel.spokenText == "critical")
        #expect(Symbol.oldReading.spokenText == "old reading")
        #expect(Symbol.commandMenu.spokenText == "Commands")
        #expect(Symbol.accountMenu.spokenText == "Account actions")
        #expect(Symbol.lastReadings.spokenText == "Last readings")
        #expect(Symbol.moveUp.spokenText == "Move up")
        #expect(Symbol.moveDown.spokenText == "Move down")
    }

    @Test("Os outros leem-se pelo texto que têm sempre ao lado")
    func theOthersAreReadByTheTextBesideThem() {
        let alone: Set<Symbol> = [
            .attentionLevel, .criticalLevel, .oldReading, .commandMenu, .accountMenu, .lastReadings, .moveUp, .moveDown,
        ]
        for symbol in Symbol.allCases where !alone.contains(symbol) {
            #expect(symbol.spokenText == nil)
        }
    }
}
