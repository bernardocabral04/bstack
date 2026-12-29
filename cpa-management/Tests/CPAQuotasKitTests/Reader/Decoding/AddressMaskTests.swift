import Foundation
import Testing

@testable import CPAQuotasKit

@Suite("A máscara do endereço e o hash da conta")
struct AddressMaskTests {
    private func masks(_ accounts: (provider: String, email: String)...) throws -> [String] {
        let body = accounts.enumerated().map { index, account in
            accountJSON(name: "credencial-\(index).json", provider: account.provider, email: account.email)
        }
        let listing = try listing(Data("{\"files\": [\(body.joined(separator: ", "))]}".utf8))
        #expect(listing.unreadableAccountCount == 0)
        return listing.accounts.map(\.maskedAddress)
    }

    @Test("a máscara é a primeira letra e o domínio")
    func firstLetterAndDomain() throws {
        #expect(try masks(("claude", "ana@example.com"), ("claude", "rui.silva+cpa@example.org")) == [
            "a…@example.com", "r…@example.org",
        ])
    }

    @Test("duas contas do mesmo provider que ficariam iguais mostram mais letras do início até se distinguirem")
    func collidingAccountsShowMoreLetters() throws {
        #expect(try masks(("claude", "ana@example.com"), ("claude", "alice@example.com"), ("claude", "bruno@example.com")) == [
            "an…@example.com", "al…@example.com", "b…@example.com",
        ])
        #expect(try masks(("codex", "marta@example.org"), ("codex", "maria@example.org"), ("codex", "mario@example.org")) == [
            "mart…@example.org", "maria…@example.org", "mario…@example.org",
        ])
    }

    @Test("quando um endereço é o início do outro, mostra-se até onde diferem")
    func oneAddressPrefixOfTheOther() throws {
        #expect(try masks(("claude", "ana@example.com"), ("claude", "anabela@example.com")) == [
            "ana…@example.com", "anab…@example.com",
        ])
    }

    @Test("contas de providers diferentes, ou de domínios diferentes, não colidem")
    func otherProvidersAndDomainsDoNotCollide() throws {
        #expect(try masks(("claude", "ana@example.com"), ("codex", "alice@example.com"), ("claude", "alice@example.org")) == [
            "a…@example.com", "a…@example.com", "a…@example.org",
        ])
    }

    @Test("a colisão vê-se sem distinguir maiúsculas, e o domínio sai em minúsculas")
    func collisionIgnoresCase() throws {
        #expect(try masks(("claude", "Ana@Example.COM"), ("claude", "alice@example.com")) == [
            "An…@example.com", "al…@example.com",
        ])
    }

    @Test("o mesmo endereço em duas credenciais é a mesma identidade: fica com a mesma máscara, sem se mostrar inteiro")
    func sameAddressTwiceKeepsTheShortMask() throws {
        #expect(try masks(("codex", "carla@example.com"), ("codex", "carla@example.com")) == [
            "c…@example.com", "c…@example.com",
        ])
        #expect(try masks(("codex", "carla@example.com"), ("codex", "carla@example.com"), ("codex", "celia@example.com")) == [
            "ca…@example.com", "ca…@example.com", "ce…@example.com",
        ])
    }

    @Test("uma conta ilegível não entra na máscara das outras")
    func unreadableAccountsDoNotWidenTheMask() throws {
        let body = listingBody(
            accountJSON(name: "a.json", email: "ana@example.com"),
            accountJSON(name: "b.json", email: "alice@example.com", removing: ["status"])
        )
        #expect(try listing(body).accounts.map(\.maskedAddress) == ["a…@example.com"])
    }

    @Test("fora do leitor o endereço só existe mascarado: nada do que a listagem escreve o traz")
    func nothingTheListingWritesHoldsTheAddress() throws {
        let listing = try listing(listingFixture("pool"))
        var dumped = ""
        dump(listing, to: &dumped)

        for text in ["\(listing)", String(reflecting: listing), dumped] {
            for local in ["ana@", "bruno@", "carla@", "duarte@"] {
                #expect(!text.contains(local))
            }
        }
    }

    @Test("dentro do leitor, o endereço completo também não se escreve num texto")
    func theFullAddressIsNeverWritten() throws {
        let address = try #require(Address("ana@example.com"))
        var dumped = ""
        dump(address, to: &dumped)

        #expect(address.local == "ana")
        for text in ["\(address)", String(reflecting: address), "\([address])", dumped] {
            #expect(!text.contains("ana"))
        }
    }

    // MARK: O hash

    @Test("a conta identifica-se fora da memória pelo SHA-256 de pool, provider e name")
    func identityHashIsTheSHA256OfPoolProviderAndName() throws {
        // Valores de `printf 'work\nclaude\nclaude-ana@example.com' | shasum -a 256`.
        let work = try listing(listingFixture("pool"), pool: .work)
        #expect(work.accounts[0].identityHash.hex == "b1e5ac7cd304d9e7d88698e38b51881f2c2485f79f763c469014a525b4d03b3b")

        let personal = try listing(listingFixture("pool"), pool: .personal)
        #expect(personal.accounts[0].identityHash.hex == "84ec7b67f3815f8912ce20082be3b8085b983598360da6decb2cfe3efc3da09c")

        let studio = try listing(listingFixture("pool"), pool: .studio)
        #expect(studio.accounts[2].identityHash.hex == "814b67bc00dd5bdcb17de1b52a04d7bf50065ba87bb66492530441c44ecb66f2")
    }

    @Test("o mesmo name noutro provider é outra conta")
    func sameNameInAnotherProviderIsAnotherAccount() throws {
        let body = listingBody(
            accountJSON(name: "claude-ana@example.com", provider: "codex")
        )
        #expect(try listing(body).accounts[0].identityHash.hex == "31466ff01d7a4b605e11c9ae0f223ecdacb4d3a854f53cd32d05298442bdc5e4")
    }

    @Test("o hash não muda com o estado, a prioridade nem as medições")
    func hashIgnoresEverythingElse() throws {
        let before = try listing(listingBody(accountJSON()))
        let after = try listing(listingBody(accountJSON(replacing: ["disabled": "true", "priority": "9", "id": "\"outro-id\""])))

        #expect(before.accounts[0].identityHash == after.accounts[0].identityHash)
    }
}
