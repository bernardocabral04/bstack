import Foundation
import Testing

@testable import CPAQuotasKit

/// Uma janela de 7 dias tal como a conta a mostra à hora dada.
private func shown(
    remaining: Double, observedAgo: TimeInterval = 5 * minute, resetIn: TimeInterval = 2 * day
) -> ShownWindow {
    let window = QuotaWindow(
        name: "7d", kind: .general, duration: 7 * day, reset: panelNow.addingTimeInterval(resetIn),
        reading: Reading(remainingPercent: remaining, observedAt: panelNow.addingTimeInterval(-observedAgo)))
    return ShownWindow(window, at: panelNow)
}

@Suite("Como a linha de uma janela se desenha, pelo que as regras dizem da medição")
struct WindowLookTests {
    @Test("uma medição atual leva o nível que as regras lhe dão")
    func aCurrentReadingTakesItsLevel() {
        #expect(WindowLook(shown(remaining: 62), kind: .reading) == .level(.normal, percent: 62))
        #expect(WindowLook(shown(remaining: 18), kind: .reading) == .level(.attention, percent: 18))
        #expect(WindowLook(shown(remaining: 4), kind: .reading) == .level(.critical, percent: 4))
    }

    @Test("uma medição antiga fica cinzenta, com o relógio e a idade, seja qual for o número")
    func anOldReadingIsGreyWhateverItsNumber() {
        for remaining in [62.0, 18, 4, 0] {
            #expect(
                WindowLook(shown(remaining: remaining, observedAgo: 3 * day), kind: .reading)
                    == .notCurrent(percent: remaining, mark: .oldReading, note: .age),
                "\(remaining)")
        }
    }

    @Test("uma medição com hora no futuro é antiga e diz «clock mismatch» no lugar da idade")
    func aReadingFromTheFutureSaysClockMismatch() {
        #expect(
            WindowLook(shown(remaining: 50, observedAgo: -10 * minute), kind: .reading)
                == .notCurrent(percent: 50, mark: .oldReading, note: .clockMismatch))
    }

    @Test("uma janela reposta sem leitura não tem barra nem número")
    func aWindowResetWithoutReadingHasNoNumber() {
        #expect(WindowLook(shown(remaining: 62, observedAgo: 2 * hour, resetIn: -hour), kind: .reading) == .resetWithoutReading)
        #expect(
            WindowLook(shown(remaining: 62, observedAgo: 2 * hour, resetIn: -hour), kind: .lastReading)
                == .resetWithoutReading)
    }

    @Test("uma das últimas medições fica cinzenta, com a idade e sem símbolo, mesmo sendo atual")
    func aLastReadingIsGreyWithoutASymbol() {
        #expect(
            WindowLook(shown(remaining: 4), kind: .lastReading) == .notCurrent(percent: 4, mark: nil, note: .age))
        #expect(
            WindowLook(shown(remaining: 70, observedAgo: 3 * day), kind: .lastReading)
                == .notCurrent(percent: 70, mark: nil, note: .age))
        #expect(
            WindowLook(shown(remaining: 70, observedAgo: -10 * minute), kind: .lastReading)
                == .notCurrent(percent: 70, mark: nil, note: .clockMismatch))
    }
}

@Suite("Os textos de uma medição que não é atual")
struct WindowStateWordingTests {
    @Test("uma medição do futuro diz «clock mismatch», em minúscula")
    func clockMismatchIsLowercase() {
        #expect(WindowWording.clockMismatch == "clock mismatch")
    }

    @Test("uma janela reposta sem leitura diz a hora da reposição e que não há medição nova")
    func aWindowResetWithoutReadingSaysWhenItReset() {
        let label = WindowWording.resetWithoutReading(at1840.addingTimeInterval(-hour), at: panelNow, in: panelRegion)
        #expect(label.text == "Reset 17:40 · no new reading")
        #expect(label.parts == [.words("Reset "), .value("17:40"), .words(" · no new reading")])
        #expect(
            WindowWording.resetWithoutReading(at1840.addingTimeInterval(-day), at: panelNow, in: panelRegion).text
                == "Reset Tue 18:40 · no new reading")
    }
}
