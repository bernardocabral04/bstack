import Foundation
import Testing

@testable import CPAQuotasKit

/// A hora dada: quarta-feira, 16 de dezembro de 2026, 17:58 UTC.
private let now = Date(timeIntervalSince1970: 1_797_443_880)
private let region = RegionSettings(locale: Locale(identifier: "en_GB"), timeZone: TimeZone(identifier: "UTC")!)

// `minute`, `hour` e `day` são os de `QueryTestSupport.swift`.

private func account(_ address: String, provider: Provider, state: AccountState = .active) -> Account {
    Account(
        pool: .work, provider: provider, id: CredentialID("id"), credentialName: CredentialName("name"),
        identityHash: AccountHash(hex: "hash"), maskedAddress: address, state: state, priority: 0,
        modelPauses: [], windows: [])
}

@Suite("Os textos da linha de uma conta")
struct AccountWordingTests {
    @Test("a conta diz o provider e o endereço mascarado")
    func theTitleIsTheProviderAndTheMaskedAddress() {
        #expect(AccountWording.title(of: account("a…@example.com", provider: .claude)) == "Claude · a…@example.com")
        #expect(AccountWording.title(of: account("br…@example.org", provider: .codex)) == "Codex · br…@example.org")
    }

    @Test("uma conta que não pode servir diz o estado, com o seu símbolo; a ativa não diz nenhum")
    func eachStateThatCannotServeHasItsTextAndSymbol() {
        let table: [AccountState: (String, Symbol)] = [
            .tokenExpired: ("Token expired", .needsReauthentication),
            .needsReauthentication: ("Needs reauthentication", .needsReauthentication),
            .unavailable: ("Unavailable", .attentionLevel),
            .error: ("Error", .attentionLevel),
            .disabled: ("Disabled", .disabledAccount),
            .unknown: ("Unknown state", .unknownState),
        ]
        for state in AccountState.allCases {
            let label = AccountWording.stateLabel(of: state)
            #expect(label?.text == table[state]?.0, "\(state)")
            #expect(label?.symbol == table[state]?.1, "\(state)")
        }
        #expect(AccountWording.stateLabel(of: .active) == nil)
    }

    @Test("a chave cortada e o triângulo vão em laranja; os outros símbolos de estado não têm cor de nível")
    func stateSymbolsThatAskForAGestureAreOrange() {
        for state in [AccountState.tokenExpired, .needsReauthentication, .unavailable, .error] {
            #expect(AccountWording.stateLabel(of: state)?.symbol.colorRole == .attention, "\(state)")
        }
        for state in [AccountState.disabled, .unknown] {
            #expect(AccountWording.stateLabel(of: state)?.symbol.colorRole == .noLevel, "\(state)")
        }
    }

    @Test("a conta sem medição diz «No reading», com maiúscula por estar no lugar de um estado")
    func noReadingIsCapitalised() {
        #expect(AccountWording.noReading == "No reading")
    }

    @Test("a marca de conta partilhada nomeia os outros pools, em minúscula")
    func theSharedMarkNamesTheOtherPools() {
        #expect(AccountWording.sharedMark(with: [.work, .studio]) == "shared with Work, Studio")
        #expect(AccountWording.sharedMark(with: [.personal]) == "shared with Personal")
    }

    @Test("a nota de pausa diz o modelo e a hora a que acaba, com a hora como valor")
    func thePauseNoteNamesTheModelAndTheEnd() {
        let today = ModelPause(model: "claude-opus-5", until: now.addingTimeInterval(42 * minute), httpStatus: 429)
        let note = AccountWording.pauseNote(today, at: now, in: region)
        #expect(note.text == "Paused for claude-opus-5 until 18:40")
        #expect(note.parts == [.words("Paused for claude-opus-5 until "), .value("18:40")])

        // 18 de dezembro de 2026 é uma sexta-feira.
        let later = ModelPause(model: "gpt-6", until: now.addingTimeInterval(2 * day - 8 * hour - 58 * minute), httpStatus: nil)
        #expect(AccountWording.pauseNote(later, at: now, in: region).text == "Paused for gpt-6 until Fri 09:00")
    }
}

@Suite("Os textos da linha de uma janela")
struct WindowWordingTests {
    @Test("a reposição de hoje escreve-se pela hora, e a outra forma é o tempo que falta")
    func aResetTodayIsWrittenByTheClock() {
        let reset = WindowWording.reset(now.addingTimeInterval(2 * hour + 15 * minute), at: now, in: region)
        #expect(reset.shown.text == "resets 20:13")
        #expect(reset.shown.parts == [.words("resets "), .value("20:13")])
        #expect(reset.other.text == "resets in 2h 15m")
    }

    @Test("a reposição noutro dia leva o dia da semana")
    func aResetOnAnotherDayCarriesTheWeekday() {
        let friday = now.addingTimeInterval(2 * day - 8 * hour - 58 * minute)
        let reset = WindowWording.reset(friday, at: now, in: region)
        #expect(reset.shown.text == "resets Fri 09:00")
        #expect(reset.other.text == "resets in 1d 15h")
    }

    @Test("a menos de 60 minutos a reposição escreve-se pelo tempo que falta, e a outra forma é a hora")
    func aResetWithinTheHourCountsDown() {
        let reset = WindowWording.reset(now.addingTimeInterval(42 * minute), at: now, in: region)
        #expect(reset.shown.text == "resets in 42m")
        #expect(reset.shown.parts == [.words("resets in "), .value("42m")])
        #expect(reset.other.text == "resets 18:40")
    }

    @Test("a troca de forma dá-se aos 60 minutos: a 60 ainda é a hora, a 59 já é o tempo que falta")
    func theFormChangesAtSixtyMinutes() {
        #expect(WindowWording.reset(now.addingTimeInterval(60 * minute), at: now, in: region).shown.text == "resets 18:58")
        #expect(
            WindowWording.reset(now.addingTimeInterval(60 * minute - 1), at: now, in: region).shown.text
                == "resets in 59m")
    }

    @Test("a idade de uma medição leva o número como valor e «old» como palavra")
    func theAgeCarriesTheNumberAsAValue() {
        let reading = Reading(remainingPercent: 12, observedAt: now.addingTimeInterval(-2 * hour - 10 * minute))
        let age = WindowWording.age(of: reading, at: now)
        #expect(age.text == "2h old")
        #expect(age.parts == [.value("2h"), .words(" old")])
        #expect(
            WindowWording.age(of: Reading(remainingPercent: 70, observedAt: now.addingTimeInterval(-3 * day)), at: now)
                .text == "3d old")
    }
}

@Suite("As notas de pausa de uma conta")
struct PauseNotesTests {
    @Test("só as pausas que ainda não acabaram à hora dada têm nota, pela ordem em que vêm")
    func onlyPausesStillRunningHaveANote() {
        let pauses = [
            ModelPause(model: "claude-opus-5", until: now.addingTimeInterval(42 * minute), httpStatus: 429),
            ModelPause(model: "claude-sonnet-5", until: now.addingTimeInterval(-minute), httpStatus: 429),
            ModelPause(model: "claude-haiku-5", until: now, httpStatus: nil),
            ModelPause(model: "gpt-6", until: now.addingTimeInterval(2 * hour), httpStatus: nil),
        ]
        #expect(
            AccountWording.pauseNotes(pauses, at: now, in: region).map(\.text) == [
                "Paused for claude-opus-5 until 18:40",
                "Paused for gpt-6 until 19:58",
            ])
        // A mesma leitura, mais tarde: a nota sai quando a pausa acaba.
        #expect(
            AccountWording.pauseNotes(pauses, at: now.addingTimeInterval(hour), in: region).map(\.text)
                == ["Paused for gpt-6 until 19:58"])
    }
}
