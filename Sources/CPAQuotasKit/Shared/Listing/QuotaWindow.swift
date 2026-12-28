import Foundation

/// Uma janela de uma conta: um período de limite que o provider aplica, com a
/// sua medição mais recente.
public struct QuotaWindow: Hashable, Sendable {
    /// O que a janela limita.
    public enum Kind: Hashable, Sendable {
        /// A janela geral: «5h», «7d».
        case general
        /// A janela por modelo: «7d · per model».
        case perModel
        /// Um nome de janela que a app não conhece: mostra-se tal como vem, e não
        /// se junta a nenhuma janela conhecida.
        case unknown
    }

    /// O nome da janela tal como o provider o escreve nos cabeçalhos.
    public let name: String
    public let kind: Kind
    /// A duração da janela. Uma janela Claude de nome desconhecido não a tem; uma
    /// janela Codex traz sempre a sua.
    public let duration: TimeInterval?
    /// A reposição: o momento em que a janela recomeça.
    public let reset: Date
    public let reading: Reading

    public init(name: String, kind: Kind, duration: TimeInterval?, reset: Date, reading: Reading) {
        self.name = name
        self.kind = kind
        self.duration = duration
        self.reset = reset
        self.reading = reading
    }
}

/// Uma medição: a quota restante de uma janela tal como o provider a comunicou,
/// com a hora em que foi observada.
public struct Reading: Hashable, Sendable {
    /// A quota restante, de 0 a 100. Vem sempre de uma medição do provider.
    public let remainingPercent: Double
    public let observedAt: Date

    public init(remainingPercent: Double, observedAt: Date) {
        self.remainingPercent = remainingPercent
        self.observedAt = observedAt
    }
}
