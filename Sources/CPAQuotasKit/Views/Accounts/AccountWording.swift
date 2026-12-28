import Foundation

/// Um texto com valores dentro: as palavras vão em SF Pro e os valores (horas,
/// datas e durações) em SF Mono.
struct ValueLabel: Hashable, Sendable {
    enum Part: Hashable, Sendable {
        case words(String)
        case value(String)
    }

    let parts: [Part]

    /// O texto por inteiro, como se lê.
    var text: String {
        parts.map { part in
            switch part {
            case .words(let text), .value(let text): text
            }
        }.joined()
    }
}

/// Os textos da linha de uma conta, escritos como a tabela «Vocabulário» do
/// ADR 0003 os escreve. Uma etiqueta que diz um estado começa por maiúscula; a
/// que qualifica a conta na própria linha, por minúscula (ADR 0010).
enum AccountWording {
    /// A conta pelo provider e pelo endereço mascarado: «Claude · a…@example.com».
    static func title(of account: Account) -> String {
        "\(account.provider.name) · \(account.maskedAddress)"
    }

    /// O estado que uma conta que não pode servir mostra no lugar dos números,
    /// com o seu símbolo. `nil` na conta ativa, que mostra as janelas.
    static func stateLabel(of state: AccountState) -> (text: String, symbol: Symbol)? {
        let symbol: Symbol
        switch state {
        case .active: return nil
        case .tokenExpired, .needsReauthentication: symbol = .needsReauthentication
        case .unavailable, .error: symbol = .attentionLevel
        case .disabled: symbol = .disabledAccount
        case .unknown: symbol = .unknownState
        }
        // As palavras de cada estado estão num só sítio: a janela da ação
        // escreve-as com as mesmas.
        return (ActionWording.state(state), symbol)
    }

    /// O que uma conta que pode servir diz à direita quando não tem nenhuma
    /// janela com medição nos últimos 7 dias.
    static let noReading = "No reading"

    /// A marca de conta partilhada: «shared with Work, Studio».
    static func sharedMark(with pools: [Pool]) -> String {
        "shared with " + pools.map(\.name).joined(separator: ", ")
    }

    /// As notas das pausas por modelo de uma conta à hora dada, pela ordem em que
    /// vêm. A leitura só traz as pausas em curso à hora em que foi feita; uma que
    /// entretanto acabou deixa de ter nota, mesmo que a leitura envelheça.
    static func pauseNotes(_ pauses: [ModelPause], at now: Date, in region: RegionSettings) -> [ValueLabel] {
        pauses.filter { $0.until > now }.map { pauseNote($0, at: now, in: region) }
    }

    /// A nota de uma pausa por modelo: «Paused for <model> until 18:40». Quando
    /// a pausa acaba noutro dia, a hora leva o dia.
    static func pauseNote(_ pause: ModelPause, at now: Date, in region: RegionSettings) -> ValueLabel {
        ValueLabel(parts: [
            .words("Paused for \(pause.model) until "),
            .value(CompactNumber.dayAndClock(pause.until, at: now, in: region)),
        ])
    }
}

/// Os textos da linha de uma janela: a reposição e a idade.
enum WindowWording {
    /// A menos disto, a reposição escreve-se pelo tempo que falta (ADR 0006).
    static let countdownSpan: TimeInterval = 60 * 60

    /// A reposição nas suas duas formas: a que a linha mostra e a outra, que
    /// aparece ao deixar o cursor sobre o texto.
    ///
    /// Escreve-se pela hora, «resets 18:40» quando é hoje e «resets Fri 09:00»
    /// noutro dia; a menos de 60 minutos passa ao tempo que falta, «resets in 42m».
    static func reset(
        _ reset: Date, at now: Date, in region: RegionSettings
    ) -> (shown: ValueLabel, other: ValueLabel) {
        let byClock = ValueLabel(parts: [
            .words("resets "), .value(CompactNumber.dayAndClock(reset, at: now, in: region)),
        ])
        let byTimeLeft = ValueLabel(parts: [
            .words("resets in "), .value(dropping(prefix: "in ", from: CompactNumber.timeLeft(until: reset, at: now))),
        ])
        return reset.timeIntervalSince(now) < countdownSpan ? (byTimeLeft, byClock) : (byClock, byTimeLeft)
    }

    /// A idade de uma medição: «2h old».
    static func age(of reading: Reading, at now: Date) -> ValueLabel {
        let suffix = " old"
        let age = CompactNumber.age(of: reading.observedAt, at: now)
        guard age.hasSuffix(suffix) else { return ValueLabel(parts: [.words(age)]) }
        return ValueLabel(parts: [.value(String(age.dropLast(suffix.count))), .words(suffix)])
    }

    /// O que uma medição com hora no futuro diz no lugar da idade (ADR 0014).
    static let clockMismatch = "clock mismatch"

    /// A janela cuja reposição já passou sem medição posterior: «Reset 18:40 · no
    /// new reading», com a hora a que repôs. Noutro dia, a hora leva o dia.
    static func resetWithoutReading(_ reset: Date, at now: Date, in region: RegionSettings) -> ValueLabel {
        ValueLabel(parts: [
            .words("Reset "), .value(CompactNumber.dayAndClock(reset, at: now, in: region)),
            .words(" · no new reading"),
        ])
    }

    private static func dropping(prefix: String, from text: String) -> String {
        text.hasPrefix(prefix) ? String(text.dropFirst(prefix.count)) : text
    }
}
