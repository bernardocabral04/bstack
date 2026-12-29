import Foundation
import Testing

import CPAQuotasKit

@Suite("O que uma conta escreve de si")
struct AccountTextTests {
    private let account = Account(
        pool: .work,
        provider: .claude,
        id: CredentialID("claude-ana@example.com"),
        credentialName: CredentialName("claude-ana@example.com"),
        identityHash: AccountHash(hex: "b1e5ac7cd304d9e7d88698e38b51881f2c2485f79f763c469014a525b4d03b3b"),
        maskedAddress: "a…@example.com",
        state: .active,
        priority: 0,
        modelPauses: [],
        windows: []
    )

    /// Tudo o que um registo ou uma mensagem de erro escreveriam de um valor.
    private func texts(of value: Any) -> [String] {
        var dumped = ""
        dump(value, to: &dumped)
        return ["\(value)", String(describing: value), String(reflecting: value), dumped]
    }

    @Test("o name da credencial nunca se escreve: só o valor pedido pelo nome o dá")
    func credentialNameIsNeverWritten() {
        let name = CredentialName("claude-ana@example.com")

        #expect(name.value == "claude-ana@example.com")
        for text in texts(of: name) + texts(of: [name]) + texts(of: Optional(name) as Any) {
            #expect(!text.contains("ana@"))
            #expect(!text.contains("claude-ana"))
        }
    }

    @Test("o id que o pool dá à conta pode trazer o endereço, e também nunca se escreve")
    func credentialIDIsNeverWritten() {
        let id = CredentialID("claude-ana@example.com")

        #expect(id.value == "claude-ana@example.com")
        for text in texts(of: id) + texts(of: [id]) + texts(of: Optional(id) as Any) {
            #expect(!text.contains("ana@"))
            #expect(!text.contains("claude-ana"))
        }
    }

    @Test("uma conta escreve-se pelo provider, o início do hash e o pool, sem endereço, nem mascarado")
    func accountIsWrittenWithoutAnAddress() {
        #expect("\(account)" == "Claude account b1e5ac7c in Work")
        for text in texts(of: account) + texts(of: [account]) + texts(of: PoolListing(pool: .work, version: nil, accounts: [account], unreadableAccountCount: 0)) {
            #expect(!text.contains("ana@"))
            #expect(!text.contains("claude-ana"))
            #expect(!text.contains("@"))
        }
    }
}
