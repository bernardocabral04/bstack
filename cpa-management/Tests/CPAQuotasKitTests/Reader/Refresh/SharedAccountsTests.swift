import Foundation
import Testing

@testable import CPAQuotasKit

@Suite("A conta partilhada")
struct SharedAccountsTests {
    private func listings(_ bodies: [Pool: Data]) throws -> [PoolListing] {
        try Pool.allCases.compactMap { pool in try bodies[pool].map { try listing($0, pool: pool) } }
    }

    @Test("É o mesmo provider com o mesmo name da credencial em mais de um pool")
    func sameProviderAndName() throws {
        let shared = accountJSON(name: "codex-eva@example.com", provider: "codex", email: "eva@example.com")
        let listings = try listings([
            .personal: listingBody(accountJSON(), shared),
            .work: listingBody(accountJSON(name: "claude-rui@example.com", email: "rui@example.com")),
            .studio: listingBody(shared),
        ])

        #expect(SharedAccounts.among(listings) == [
            SharedAccount(
                provider: .codex,
                credentialName: CredentialName("codex-eva@example.com"),
                pools: [.personal, .studio]
            )
        ])
    }

    @Test("Duas credenciais com o mesmo endereço e outro name não são uma conta partilhada")
    func sameAddressIsNotShared() throws {
        let listings = try listings([
            .personal: listingBody(accountJSON(name: "claude-1-ana@example.com", email: "ana@example.com")),
            .work: listingBody(accountJSON(name: "claude-2-ana@example.com", email: "ana@example.com")),
        ])

        #expect(SharedAccounts.among(listings).isEmpty)
    }

    @Test("O mesmo name em providers diferentes não é uma conta partilhada")
    func otherProviderIsNotShared() throws {
        let listings = try listings([
            .personal: listingBody(accountJSON(name: "eva@example.com", provider: "claude", email: "eva@example.com")),
            .work: listingBody(accountJSON(name: "eva@example.com", provider: "codex", email: "eva@example.com")),
        ])

        #expect(SharedAccounts.among(listings).isEmpty)
    }

    @Test("O mesmo name duas vezes no mesmo pool não é uma conta partilhada")
    func twiceInOnePoolIsNotShared() throws {
        let listings = try listings([.work: listingBody(accountJSON(), accountJSON())])

        #expect(SharedAccounts.among(listings).isEmpty)
    }
}
