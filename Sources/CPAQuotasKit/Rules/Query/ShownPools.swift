import Foundation

/// Um pool tal como a consulta o mostra a uma hora dada: o que o ícone e o
/// painel dizem dele, sem que nenhuma vista o calcule.
public struct ShownPool: Hashable, Sendable {
    public let pool: Pool
    /// Como o pool foi lido da última vez.
    public let status: PoolReadStatus
    /// O nível do pool; `noCurrentData` quando não há dados atuais.
    public let level: PoolLevel
    /// A hora da última vez que o pool foi lido, por inteiro ou em parte. `nil`
    /// enquanto o pool não for lido desde o arranque, e num pool sem acesso.
    public let lastReadAt: Date?
    /// Os providers com contas neste pool, Claude e depois Codex. Vazio num pool
    /// que não mostra contas.
    public let providers: [ShownProvider]
}

/// Um provider num pool: o seu total e as suas contas, pela ordem.
public struct ShownProvider: Hashable, Sendable {
    public let provider: Provider
    public let total: PoolTotal
    public let accounts: [ShownAccount]
}

/// Uma conta num pool, com as janelas que mostra.
public struct ShownAccount: Hashable, Sendable {
    public let account: Account
    /// Os outros pools onde a conta está registada, pela ordem fixa dos pools.
    /// Vazio quando não é uma conta partilhada.
    public let sharedWith: [Pool]
    /// As janelas com medição nos últimos 7 dias, da mais curta para a mais
    /// longa. Vazio quando não há medição.
    public let windows: [ShownWindow]
}

extension PoolListing {
    /// As contas de um provider pela ordem em que se mostram: pela prioridade, da
    /// mais alta para a mais baixa, e pelo endereço mascarado em empate. Vale
    /// para qualquer provider: o Codex tem prioridade como o Claude.
    public func orderedAccounts(of provider: Provider) -> [Account] {
        accounts
            .filter { $0.provider == provider }
            .sorted { left, right in
                if left.priority != right.priority { return left.priority > right.priority }
                if left.maskedAddress != right.maskedAddress { return left.maskedAddress < right.maskedAddress }
                // Para a linha ficar sempre no mesmo sítio, venha a resposta como vier.
                return left.credentialName.value < right.credentialName.value
            }
    }
}

extension RefreshState {
    /// Os pools de que uma leitura já disse alguma coisa, por Personal, Work,
    /// Studio, tal como se mostram à hora dada. Vazio antes da primeira consulta.
    public func shownPools(at now: Date) -> [ShownPool] {
        let levels = levels(at: now)
        let listings = sharedListings
        return Pool.allCases.compactMap { pool in
            guard let state = pools[pool] else { return nil }
            return ShownPool(
                pool: pool,
                status: state.status,
                level: levels[pool] ?? .noCurrentData,
                lastReadAt: state.lastReadAt,
                providers: listings[pool].map { shownProviders(in: $0, at: now) } ?? []
            )
        }
    }

    private func shownProviders(in listing: PoolListing, at now: Date) -> [ShownProvider] {
        Provider.allCases.compactMap { provider in
            guard let total = listing.total(of: provider, at: now) else { return nil }
            return ShownProvider(
                provider: provider,
                total: total,
                accounts: listing.orderedAccounts(of: provider).map { account in
                    ShownAccount(
                        account: account,
                        sharedWith: pools(sharing: account).filter { $0 != account.pool },
                        windows: account.shownWindows(at: now)
                    )
                }
            )
        }
    }
}
