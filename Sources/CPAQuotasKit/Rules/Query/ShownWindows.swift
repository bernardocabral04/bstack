import Foundation

/// Uma janela tal como a conta a mostra a uma hora dada: o nome, e o estado, o
/// número e o nível da sua medição.
public struct ShownWindow: Hashable, Sendable {
    public let window: QuotaWindow
    /// O nome com que a janela se mostra: a duração nas conhecidas («5h», «7d»,
    /// «7d · per model»), e o nome tal como vem numa desconhecida.
    public let label: String
    public let state: ReadingState
    /// A quota restante. `nil` numa janela reposta sem leitura.
    public let remainingPercent: Double?
    /// O nível pelos limiares. `nil` quando a medição não é atual.
    public let level: QuotaLevel?

    init(_ window: QuotaWindow, at now: Date) {
        self.window = window
        label = window.label
        state = window.readingState(at: now)
        remainingPercent = window.remainingPercent(at: now)
        level = window.level(at: now)
    }
}

extension QuotaWindow {
    /// Uma janela mostra-se enquanto a sua medição tiver até 7 dias.
    static let longestShownReading: TimeInterval = 7 * 86400
    /// A duração da janela geral de 7 dias, a do total do pool.
    static let sevenDays: TimeInterval = 7 * 86400

    /// O nome com que a janela se mostra.
    public var label: String {
        guard let duration else { return name }
        switch kind {
        case .general: return CompactNumber.duration(duration)
        case .perModel: return CompactNumber.duration(duration) + " · per model"
        case .unknown: return name
        }
    }
}

extension Account {
    /// As janelas que a conta mostra à hora dada: as que têm medição nos últimos
    /// 7 dias, da mais curta para a mais longa, com as de nome desconhecido depois
    /// das conhecidas. Vazio quando não há medição («No reading»).
    ///
    /// Duas janelas gerais Codex com a mesma duração são uma só, com a medição
    /// mais recente.
    public func shownWindows(at now: Date) -> [ShownWindow] {
        mergedWindows
            .filter { now.timeIntervalSince($0.reading.observedAt) <= QuotaWindow.longestShownReading }
            .sorted(by: Self.shownBefore)
            .map { ShownWindow($0, at: now) }
    }

    /// A janela geral de 7 dias da conta à hora dada, a que entra no total do
    /// pool. `nil` quando a conta não a mostra.
    func generalSevenDayWindow(at now: Date) -> ShownWindow? {
        shownWindows(at: now).first { $0.window.kind == .general && $0.window.duration == QuotaWindow.sevenDays }
    }

    /// As janelas da conta, com as gerais Codex da mesma duração juntas numa só.
    private var mergedWindows: [QuotaWindow] {
        guard provider == .codex else { return windows }
        var merged: [QuotaWindow] = []
        var generalByDuration: [TimeInterval: Int] = [:]
        // Pelo nome, para num empate de horas ficar sempre a mesma.
        for window in windows.sorted(by: { $0.name.lowercased() < $1.name.lowercased() }) {
            guard window.kind == .general, let duration = window.duration else {
                merged.append(window)
                continue
            }
            if let index = generalByDuration[duration] {
                if window.reading.observedAt > merged[index].reading.observedAt { merged[index] = window }
            } else {
                generalByDuration[duration] = merged.count
                merged.append(window)
            }
        }
        return merged
    }

    /// A ordem das janelas: as conhecidas antes das desconhecidas; da mais curta
    /// para a mais longa; a geral antes da por modelo; e pelo nome.
    private static func shownBefore(_ left: QuotaWindow, _ right: QuotaWindow) -> Bool {
        func key(_ window: QuotaWindow) -> (Int, TimeInterval, Int, String) {
            (
                window.kind == .unknown ? 1 : 0,
                window.duration ?? .infinity,
                window.kind == .general ? 0 : 1,
                window.name.lowercased()
            )
        }
        return key(left) < key(right)
    }
}
