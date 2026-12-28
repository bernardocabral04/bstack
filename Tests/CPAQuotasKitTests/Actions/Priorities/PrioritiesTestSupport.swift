import Foundation

@testable import CPAQuotasKit

// Contas e pools fictícios para os testes de mudar prioridades. Os endereços
// são inventados, nos domínios que a guarda permite.

enum PrioritiesSample {
    /// Uma conta de um pool, com o endereço mascarado que o leitor lhe daria.
    static func account(
        _ masked: String, provider: Provider = .claude, pool: Pool = .personal, state: AccountState = .active,
        priority: Int
    ) -> Account {
        let name = "\(provider)-\(masked)"
        return Account(
            pool: pool, provider: provider, id: CredentialID("id-\(name)"), credentialName: CredentialName(name),
            identityHash: AccountHash(hex: name), maskedAddress: masked, state: state, priority: priority,
            modelPauses: [], windows: [])
    }

    static func listing(_ accounts: [Account], pool: Pool = .personal) -> PoolListing {
        PoolListing(pool: pool, version: nil, accounts: accounts, unreadableAccountCount: 0)
    }
}
