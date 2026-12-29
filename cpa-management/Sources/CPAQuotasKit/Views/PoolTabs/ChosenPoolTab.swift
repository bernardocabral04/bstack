import Foundation
import Observation

/// Remember only a pool ID. Fixtures pass nil and never change preferences.
@MainActor
@Observable
public final class ChosenPoolTab {
    /// O nome com que se guarda nas preferências.
    nonisolated static let key = "chosenPoolTab"

    /// O pool do separador escolhido. Guarda-se a cada escolha.
    public var pool: Pool {
        didSet { defaults?.set(Self.stored(pool), forKey: Self.key) }
    }

    @ObservationIgnored private let defaults: UserDefaults?

    /// - Parameter defaults: onde se guarda; `nil` para ficar só em memória.
    public init(defaults: UserDefaults?) {
        self.defaults = defaults
        pool = Self.opening(stored: defaults?.string(forKey: Self.key))
    }

    /// A removed or renamed pool falls back to the first configured entry.
    nonisolated static func opening(stored: String?, pools: [Pool] = Pool.allCases) -> Pool {
        pools.first { $0.id == stored } ?? pools.first ?? .personal
    }

    nonisolated static func stored(_ pool: Pool) -> String { pool.id }
}
