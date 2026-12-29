import Foundation

extension PoolListing {
    /// O pool respondeu em parte: uma das suas contas é ilegível ou de estado
    /// desconhecido. A regra não tem memória: a mesma listagem dá sempre a mesma
    /// leitura.
    public var isPartial: Bool {
        unreadableAccountCount > 0 || accounts.contains { $0.state == .unknown }
    }
}

extension AccountState {
    /// A conta pede um gesto: havendo outra que serve, põe o pool em atenção. Uma
    /// conta desativada não sinaliza nada, e a de estado desconhecido sinaliza
    /// por o pool ter respondido em parte.
    var signalsAttention: Bool {
        switch self {
        case .tokenExpired, .needsReauthentication, .unavailable, .error: true
        case .active, .disabled, .unknown: false
        }
    }
}

extension RefreshState {
    /// A última consulta bem-sucedida vale como atual até ter isto.
    static let currentDataLimit: TimeInterval = 10 * 60

    /// Há dados atuais: houve uma consulta bem-sucedida, e não tem mais de 10 minutos.
    public func hasCurrentData(at now: Date) -> Bool {
        guard let lastRefreshAt else { return false }
        return now.timeIntervalSince(lastRefreshAt) <= Self.currentDataLimit
    }

    /// O nível de cada um dos pools à hora dada. Sem dados atuais,
    /// `noCurrentData` substitui o nível de todos. Um pool de que nenhuma leitura
    /// disse nada também não tem dados: fica em `noCurrentData`.
    public func levels(at now: Date) -> [Pool: PoolLevel] {
        let current = hasCurrentData(at: now)
        let listings = sharedListings
        var levels: [Pool: PoolLevel] = [:]
        for pool in Pool.allCases {
            guard current, let state = pools[pool] else {
                levels[pool] = .noCurrentData
                continue
            }
            levels[pool] = Self.level(status: state.status, listing: listings[pool], at: now)
        }
        return levels
    }

    /// A última leitura de cada pool que mostra contas, com a conta partilhada a
    /// levar a mesma medição em todos.
    var sharedListings: [Pool: PoolListing] {
        let listings = SharedReadings.applied(to: Pool.allCases.compactMap { pools[$0]?.lastReading })
        return Dictionary(uniqueKeysWithValues: listings.map { ($0.pool, $0) })
    }

    /// O nível de um pool: a situação mais grave das que a sua leitura mostra,
    /// calculada sobre o total tal como é mostrado, medições antigas incluídas.
    ///
    /// Uma conta desativada, uma pausa por modelo, uma medição antiga e a versão
    /// desconhecida não sinalizam nada; um total «at least» e um total «No
    /// reading» não sinalizam por quota.
    static func level(status: PoolReadStatus, listing: PoolListing?, at now: Date) -> PoolLevel {
        var gravest = Gravity.normal
        switch status {
        case .unreachable: gravest = .critical
        case .noAccess, .partial: gravest = .attention
        case .read: break
        }
        guard let listing else { return gravest.level }
        if listing.isPartial { gravest = max(gravest, .attention) }
        for provider in Provider.allCases {
            switch listing.total(of: provider, at: now) {
            case nil, .noReading:
                break
            case .noAccountCanServe:
                gravest = .critical
            case .sum(let sum):
                switch sum.level {
                case .critical: gravest = .critical
                case .attention: gravest = max(gravest, .attention)
                case .normal, nil: break
                }
            }
            // Havendo outra que serve; sem nenhuma, o provider já é crítico.
            if listing.accounts.contains(where: { $0.provider == provider && $0.state.signalsAttention }) {
                gravest = max(gravest, .attention)
            }
        }
        return gravest.level
    }

    /// A gravidade de uma situação, para ficar a mais grave.
    private enum Gravity: Int, Comparable {
        case normal
        case attention
        case critical

        var level: PoolLevel {
            switch self {
            case .normal: .normal
            case .attention: .attention
            case .critical: .critical
            }
        }

        static func < (left: Gravity, right: Gravity) -> Bool { left.rawValue < right.rawValue }
    }
}
