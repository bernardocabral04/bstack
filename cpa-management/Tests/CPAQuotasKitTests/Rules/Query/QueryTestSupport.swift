import Foundation

@testable import CPAQuotasKit

// O que os testes das regras da consulta partilham: a hora dada e a forma curta
// de escrever janelas, contas e leituras fictícias.

/// A hora dada aos testes: quarta-feira, 16 de dezembro de 2026, 12:00 UTC.
let queryNow = Date(timeIntervalSince1970: 1_797_422_400)

let minute: TimeInterval = 60
let hour: TimeInterval = 3600
let day: TimeInterval = 86400

/// Uma janela fictícia. Por omissão: a geral de 7 dias, medida há 10 minutos, com
/// a reposição daqui a 3 dias.
func window(
    _ name: String = "7d",
    kind: QuotaWindow.Kind = .general,
    duration: TimeInterval? = 7 * day,
    remaining: Double = 62,
    observedAgo: TimeInterval = 10 * minute,
    resetIn: TimeInterval = 3 * day,
    now: Date = queryNow
) -> QuotaWindow {
    QuotaWindow(
        name: name,
        kind: kind,
        duration: duration,
        reset: now.addingTimeInterval(resetIn),
        reading: Reading(remainingPercent: remaining, observedAt: now.addingTimeInterval(-observedAgo))
    )
}

/// Uma conta fictícia. O `name` da credencial sai do provider e do endereço.
func account(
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

/// A listagem fictícia de um pool.
func listing(
    _ pool: Pool = .work,
    version: CPAVersion? = CPAVersion(major: 8, minor: 1, patch: 27),
    unreadable: Int = 0,
    _ accounts: Account...
) -> PoolListing {
    PoolListing(pool: pool, version: version, accounts: accounts, unreadableAccountCount: unreadable)
}
