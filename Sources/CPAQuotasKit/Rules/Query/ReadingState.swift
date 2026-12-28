import Foundation

/// O estado de uma medição a uma hora dada. A app calcula-o sozinha, a partir da
/// hora em que a medição foi observada, da reposição e da duração da janela.
public enum ReadingState: Hashable, Sendable {
    /// A medição atual: o seu número conta, e marca a janela pelos limiares.
    case current
    /// A medição antiga: o número continua visível, marcado como antigo.
    /// - Parameter clockMismatch: a medição vem do futuro, e no lugar da idade
    ///   diz-se «clock mismatch».
    case old(clockMismatch: Bool)
    /// A reposição já passou sem medição posterior: não há quota restante conhecida.
    case resetWithoutReading
}

/// O nível que uma quota restante dá, pelos limiares de 20% e de 5%.
public enum QuotaLevel: CaseIterable, Hashable, Sendable {
    case normal
    case attention
    case critical

    /// O limiar de atenção, em quota restante.
    public static let attentionThreshold: Double = 20
    /// O limiar crítico, em quota restante.
    public static let criticalThreshold: Double = 5

    /// Nos 20% ou menos é atenção, e nos 5% ou menos crítico. Compara-se a
    /// percentagem arredondada a duas casas, como o relatório do CLI de gestão.
    public init(remainingPercent: Double) {
        let remainingPercent = remainingPercent.roundedToHundredths
        if remainingPercent <= Self.criticalThreshold {
            self = .critical
        } else if remainingPercent <= Self.attentionThreshold {
            self = .attention
        } else {
            self = .normal
        }
    }
}

extension Double {
    /// O número arredondado a duas casas, como o `round(x, 2)` do Python: a partir
    /// do valor exato que o número guarda. 20,005 guarda-se logo abaixo do meio e
    /// dá 20; multiplicar primeiro por 100 dava 2000,5, e 20,01 (ADR 0019).
    var roundedToHundredths: Double {
        // Sem `locale`, o separador decimal é sempre o ponto.
        Double(String(format: "%.2f", self)) ?? self
    }
}

extension QuotaWindow {
    /// Uma medição com mais do que isto é antiga, seja qual for a janela.
    static let oldestCurrentReading: TimeInterval = 24 * 3600
    /// Quanto a hora de uma medição pode ir à frente da hora dada sem ser do futuro.
    static let clockTolerance: TimeInterval = 2 * 60

    /// O estado da medição desta janela à hora dada.
    ///
    /// `resetWithoutReading` quando a reposição já passou; senão `old` quando a
    /// medição tem mais de 24 horas, é mais velha do que a duração da janela ou
    /// vem mais de 2 minutos no futuro; senão atual.
    public func readingState(at now: Date) -> ReadingState {
        if reset <= now { return .resetWithoutReading }
        let age = now.timeIntervalSince(reading.observedAt)
        if age < -Self.clockTolerance { return .old(clockMismatch: true) }
        // Uma janela sem duração conhecida só envelhece pelas 24 horas.
        let limit = min(duration ?? Self.oldestCurrentReading, Self.oldestCurrentReading)
        return age > limit ? .old(clockMismatch: false) : .current
    }

    /// A quota restante que a janela mostra à hora dada. Uma janela reposta sem
    /// leitura não tem número: nunca um 100% presumido.
    public func remainingPercent(at now: Date) -> Double? {
        switch readingState(at: now) {
        case .current, .old: reading.remainingPercent
        case .resetWithoutReading: nil
        }
    }

    /// O nível da janela à hora dada, pelos limiares. Só uma medição atual marca a
    /// sua janela: uma antiga e uma janela reposta sem leitura não têm nível.
    public func level(at now: Date) -> QuotaLevel? {
        switch readingState(at: now) {
        case .current: QuotaLevel(remainingPercent: reading.remainingPercent)
        case .old, .resetWithoutReading: nil
        }
    }
}
