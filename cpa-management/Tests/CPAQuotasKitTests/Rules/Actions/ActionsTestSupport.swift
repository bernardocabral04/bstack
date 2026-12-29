import Foundation

@testable import CPAQuotasKit

// O que os testes das regras das ações partilham: a forma curta de escrever
// contas, listagens e leituras de pools fictícias.

/// A hora dada aos testes: quarta-feira, 16 de dezembro de 2026, 12:00 UTC.
let actionsNow = Date(timeIntervalSince1970: 1_797_422_400)

/// Uma versão do CLIProxyAPI que deixa fazer tudo.
let currentVersion = CPAVersion(major: 8, minor: 1, patch: 27)

/// Uma conta fictícia para as ações. O `name` da credencial sai do provider e
/// do endereço.
func actionAccount(
    _ address: String = "a…@example.com",
    pool: Pool = .work,
    provider: Provider = .claude,
    state: AccountState = .active,
    priority: Int = 0,
    name: String? = nil,
    pauses: [ModelPause] = [],
    windows: [QuotaWindow] = []
) -> Account {
    let name = name ?? "\(provider.name.lowercased())-\(address)"
    return Account(
        pool: pool,
        provider: provider,
        id: CredentialID("id-\(name)"),
        credentialName: CredentialName(name),
        identityHash: AccountHash(hex: "hash-\(pool.name)-\(name)"),
        maskedAddress: address,
        state: state,
        priority: priority,
        modelPauses: pauses,
        windows: windows
    )
}

/// A listagem fictícia de um pool, com as contas a ficarem nesse pool.
func actionListing(
    _ pool: Pool = .work,
    version: CPAVersion? = currentVersion,
    unreadable: Int = 0,
    _ accounts: [Account]
) -> PoolListing {
    PoolListing(pool: pool, version: version, accounts: accounts, unreadableAccountCount: unreadable)
}

/// O estado de um pool na loja, lido agora.
func stored(_ listing: PoolListing?, as status: PoolReadStatus = .read) -> PoolState {
    PoolState(status: status, lastReading: listing, lastReadAt: listing == nil ? nil : actionsNow)
}

/// A loja com os pools dados. Onde nada se diz, o pool foi lido e tem uma conta só sua.
func storeState(_ pools: [Pool: PoolState]) -> RefreshState {
    var all: [Pool: PoolState] = [:]
    for pool in Pool.allCases {
        let own = actionAccount("o…@example.com", pool: pool, name: "claude-only-\(pool.name)")
        all[pool] = pools[pool] ?? stored(actionListing(pool, [own]))
    }
    return RefreshState(pools: all, lastRefreshAt: actionsNow, lastAttempt: nil, sharedAccounts: [])
}
