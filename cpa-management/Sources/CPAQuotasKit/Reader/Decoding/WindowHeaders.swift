import Foundation

/// As janelas de uma conta, lidas dos cabeçalhos do provider que o pool guarda em
/// `quota` e em cada `model_quotas`.
///
/// Os nomes dos cabeçalhos comparam-se sem distinguir maiúsculas. Por janela vale
/// a medição mais recente. A percentagem é sempre a quota restante que o provider
/// mediu: de onde não veio medição não sai janela. Um cabeçalho que não se lê
/// perde só a sua janela.
enum WindowHeaders {
    /// - Parameter groups: `quota` primeiro, depois cada `model_quotas`. Num empate
    ///   de horas vale o grupo que vier primeiro.
    static func windows(of provider: Provider, in groups: [ContractQuota]) -> [QuotaWindow] {
        var latest: [String: QuotaWindow] = [:]
        for group in groups {
            // Sem hora de observação não há medição.
            guard let observedAt = group.observedAt else { continue }
            let headers = Headers(group.signals)
            let found =
                switch provider {
                case .claude: claudeWindows(in: headers, observedAt: observedAt)
                case .codex: codexWindows(in: headers, observedAt: observedAt)
                }
            for window in found {
                let key = window.name.lowercased()
                if let kept = latest[key], kept.reading.observedAt >= window.reading.observedAt { continue }
                latest[key] = window
            }
        }
        // Uma ordem estável; a ordem em que as janelas se mostram é das regras.
        return latest.sorted { $0.key < $1.key }.map(\.value)
    }

    // MARK: Claude

    private static let claudePrefix = "anthropic-ratelimit-unified-"
    private static let claudeUtilization = "-utilization"
    private static let claudeReset = "-reset"

    /// As janelas Claude que a app conhece, pelo nome que o provider lhes dá.
    private static let knownClaudeWindows: [String: (kind: QuotaWindow.Kind, duration: TimeInterval)] = [
        "5h": (.general, 5 * 3600),
        "7d": (.general, 7 * 86400),
        "7d_oi": (.perModel, 7 * 86400),
    ]

    /// No Claude, uma janela são dois cabeçalhos: a utilização, de 0 a 1, e a
    /// reposição, em segundos Unix. A quota restante é 1 menos a utilização, vezes
    /// 100, pela mesma conta do CLI de gestão: por outra ordem, as centésimas saíam
    /// diferentes das do relatório.
    private static func claudeWindows(in headers: Headers, observedAt: Date) -> [QuotaWindow] {
        headers.names(between: claudePrefix, and: claudeUtilization).compactMap { name in
            let prefix = claudePrefix + name.lowercased()
            guard let utilization = headers.number(prefix + claudeUtilization),
                let remaining = remaining(used: utilization, left: (1 - utilization) * 100),
                let reset = headers.instant(prefix + claudeReset)
            else { return nil }
            let known = knownClaudeWindows[name.lowercased()]
            return QuotaWindow(
                name: name,
                kind: known?.kind ?? .unknown,
                duration: known?.duration,
                reset: reset,
                reading: Reading(remainingPercent: remaining, observedAt: observedAt)
            )
        }
    }

    // MARK: Codex

    private static let codexPrefix = "x-codex-"
    private static let codexUsedPercent = "-used-percent"
    private static let codexResetAt = "-reset-at"
    private static let codexWindowMinutes = "-window-minutes"

    /// As janelas Codex que a app conhece: as duas janelas gerais da conta.
    private static let knownCodexWindows: Set<String> = ["primary", "secondary"]

    /// No Codex, uma janela são três cabeçalhos: a percentagem usada, a hora da
    /// reposição, em segundos Unix, e os minutos da janela. Uma janela de 0
    /// minutos ignora-se. O nome sai tal como vem; as regras chamam as janelas
    /// gerais pela duração. Um nome novo é outro limite, que a app não conhece:
    /// sai como desconhecido, com a duração que traz.
    private static func codexWindows(in headers: Headers, observedAt: Date) -> [QuotaWindow] {
        headers.names(between: codexPrefix, and: codexUsedPercent).compactMap { name in
            let prefix = codexPrefix + name.lowercased()
            guard let used = headers.number(prefix + codexUsedPercent),
                let remaining = remaining(used: used, left: 100 - used),
                let reset = headers.instant(prefix + codexResetAt),
                let minutes = headers.integer(prefix + codexWindowMinutes), minutes > 0
            else { return nil }
            return QuotaWindow(
                name: name,
                kind: knownCodexWindows.contains(name.lowercased()) ? .general : .unknown,
                duration: TimeInterval(minutes) * 60,
                reset: reset,
                reading: Reading(remainingPercent: remaining, observedAt: observedAt)
            )
        }
    }

    /// A quota restante, de 0 a 100, a partir do que o provider diz que se usou e
    /// do que isso deixa. Um uso abaixo de zero não é medição: nunca um 100%
    /// presumido. Acima do máximo é uma conta esgotada, com 0% (ADR 0019).
    private static func remaining(used: Double, left: Double) -> Double? {
        used < 0 ? nil : max(left, 0)
    }
}

/// Os cabeçalhos de um grupo, com os nomes sem distinção de maiúsculas.
private struct Headers {
    /// Por nome em minúsculas: o nome tal como veio e o valor.
    private let byName: [String: (name: String, value: String)]

    init(_ signals: [String: String]) {
        var byName: [String: (name: String, value: String)] = [:]
        // Dois nomes que só diferem nas maiúsculas: fica sempre o mesmo.
        for (name, value) in signals.sorted(by: { $0.key < $1.key }) {
            byName[name.lowercased()] = (name, value)
        }
        self.byName = byName
    }

    /// Os nomes de janela: o que cada cabeçalho tem entre o prefixo e o sufixo,
    /// escrito tal como veio.
    func names(between prefix: String, and suffix: String) -> [String] {
        byName.keys.sorted().compactMap { lowercased in
            guard lowercased.hasPrefix(prefix), lowercased.hasSuffix(suffix),
                lowercased.count > prefix.count + suffix.count,
                let original = byName[lowercased]?.name
            else { return nil }
            return String(original.dropFirst(prefix.count).dropLast(suffix.count))
        }
    }

    /// Um número finito.
    func number(_ name: String) -> Double? {
        guard let value = byName[name]?.value, let number = Double(value), number.isFinite else { return nil }
        return number
    }

    /// Um número inteiro.
    func integer(_ name: String) -> Int? {
        byName[name].flatMap { Int($0.value) }
    }

    /// Uma hora em segundos Unix.
    func instant(_ name: String) -> Date? {
        integer(name).map { Date(timeIntervalSince1970: TimeInterval($0)) }
    }
}
