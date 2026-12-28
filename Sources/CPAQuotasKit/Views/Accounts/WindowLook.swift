/// Como a linha de uma janela se desenha, pelo que as regras dizem da sua
/// medição. Não calcula estado nem nível: lê os que as regras deram.
enum WindowLook: Hashable, Sendable {
    /// O que se escreve no lugar da reposição de uma medição que não é atual.
    enum Note: Hashable, Sendable {
        /// A idade da medição: «3d old».
        case age
        /// A medição vem do futuro: «clock mismatch» no lugar da idade.
        case clockMismatch
    }

    /// Uma medição atual, com o nível que as regras lhe dão: a barra na cor do
    /// nível, o símbolo de nível e a reposição.
    case level(QuotaLevel, percent: Double)
    /// Um número que não é quota disponível agora: a barra cinzenta e o número em
    /// texto secundário, sem cor do semáforo nem símbolo de nível, seja qual for
    /// o número. Uma medição antiga leva o relógio; uma das últimas medições de
    /// uma conta que não pode servir não leva símbolo.
    case notCurrent(percent: Double, mark: Symbol?, note: Note)
    /// A reposição já passou sem medição posterior: nem barra nem número.
    case resetWithoutReading

    /// A forma da linha sem o seu número: o que distingue duas linhas com o
    /// mesmo número escrito.
    var withoutNumber: WindowLook {
        switch self {
        case .level(let level, _): .level(level, percent: 0)
        case .notCurrent(_, let mark, let note): .notCurrent(percent: 0, mark: mark, note: note)
        case .resetWithoutReading: .resetWithoutReading
        }
    }

    init(_ window: ShownWindow, kind: WindowRow.Kind) {
        guard let percent = window.remainingPercent else {
            self = .resetWithoutReading
            return
        }
        switch window.state {
        case .resetWithoutReading:
            self = .resetWithoutReading
        case .current:
            if kind == .reading, let level = window.level {
                self = .level(level, percent: percent)
            } else {
                self = .notCurrent(percent: percent, mark: nil, note: .age)
            }
        case .old(let clockMismatch):
            self = .notCurrent(
                percent: percent,
                mark: kind == .reading ? .oldReading : nil,
                note: clockMismatch ? .clockMismatch : .age)
        }
    }
}
