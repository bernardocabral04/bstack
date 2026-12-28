import Foundation
import Testing

@testable import CPAQuotasKit

@Suite("A listagem de um pool, descodificada")
struct ListingDecodingTests {
    @Test("saem as contas Claude e Codex do pool, pela ordem da resposta, com o provider e o endereço mascarado")
    func claudeAndCodexAccountsAreDecoded() throws {
        let listing = try listing(listingFixture("pool"))

        #expect(listing.pool == .work)
        #expect(listing.unreadableAccountCount == 0)
        #expect(listing.accounts.map(\.provider) == [.claude, .claude, .codex])
        #expect(listing.accounts.map(\.maskedAddress) == ["a…@example.com", "b…@example.org", "c…@example.com"])
        #expect(listing.accounts.map(\.pool) == [.work, .work, .work])
    }

    @Test("as contas de outros providers são ignoradas, mesmo sem os campos do contrato")
    func otherProvidersAreIgnored() throws {
        let body = listingBody(
            accountJSON(),
            accountJSON(name: "gemini-duarte@example.com", provider: "gemini", email: "duarte@example.com"),
            "{\"name\": \"devin-sem-campos.json\", \"provider\": \"devin\"}"
        )
        let listing = try listing(body)

        #expect(listing.accounts.map(\.maskedAddress) == ["a…@example.com"])
        #expect(listing.unreadableAccountCount == 0)
    }

    @Test("o provider lê-se sem distinguir maiúsculas")
    func providerIsReadWithoutCase() throws {
        let listing = try listing(listingBody(accountJSON(provider: "Claude"), accountJSON(provider: "CODEX")))

        #expect(listing.accounts.map(\.provider) == [.claude, .codex])
    }

    @Test("o id da conta, a prioridade e o name da credencial saem como vêm")
    func idPriorityAndCredentialName() throws {
        let listing = try listing(listingFixture("pool"))
        let ana = listing.accounts[0]
        let carla = listing.accounts[2]

        #expect(ana.id.value == "claude-ana@example.com")
        #expect(ana.priority == 2)
        #expect(ana.credentialName.value == "claude-ana@example.com")
        #expect(carla.priority == -1)
    }

    @Test("uma conta sem priority vale 0")
    func missingPriorityIsZero() throws {
        let listing = try listing(listingBody(accountJSON(removing: ["priority"])))

        #expect(listing.accounts.map(\.priority) == [0])
        #expect(listing.unreadableAccountCount == 0)
    }

    // MARK: A tolerância do contrato

    @Test("um campo a mais ignora-se, no topo, na conta, numa pausa e numa medição")
    func extraFieldsAreIgnored() throws {
        let account = accountJSON(replacing: [
            "new_field": "{\"deep\": [1, 2, 3]}",
            "status_message": "\"quota exhausted\"",
            "cooldowns": """
                [{"scope": "model", "model_key": "claude-opus-5", "http_status": 429,
                  "retry_at": "2026-12-16T15:40:00Z", "new_cooldown_field": true}]
                """,
            "quota": """
                {"observed_at": "2026-12-16T11:30:00Z", "new_quota_field": 7,
                 "signals": {"Anthropic-Ratelimit-Unified-7d-Utilization": "0.5",
                             "Anthropic-Ratelimit-Unified-7d-Reset": "1797670800",
                             "Retry-After": "12"}}
                """,
        ])
        let body = Data("{\"observed_at\": \"2026-12-16T12:00:00Z\", \"total\": 1, \"files\": [\(account)]}".utf8)
        let listing = try listing(body)

        #expect(listing.unreadableAccountCount == 0)
        #expect(listing.accounts.count == 1)
        #expect(listing.accounts[0].state == .active)
        #expect(listing.accounts[0].modelPauses.map(\.model) == ["claude-opus-5"])
        #expect(listing.accounts[0].windows.map(\.name) == ["7d"])
    }

    @Test(
        "uma conta a que falta um campo do contrato sai como ilegível, sem deitar abaixo as outras",
        arguments: [
            "id", "name", "provider", "email", "status", "disabled", "unavailable",
            "requires_sign_in", "renewal_state", "cooldowns", "quota",
        ]
    )
    func accountMissingContractFieldIsUnreadable(field: String) throws {
        let body = listingBody(
            accountJSON(removing: [field]),
            accountJSON(name: "claude-bruno@example.org", email: "bruno@example.org")
        )
        let listing = try listing(body)

        #expect(listing.unreadableAccountCount == 1)
        #expect(listing.accounts.map(\.maskedAddress) == ["b…@example.org"])
    }

    @Test(
        "uma conta com um campo do contrato de outro tipo sai como ilegível",
        arguments: [
            ("provider", "7"),
            ("id", "12"),
            ("disabled", "\"no\""),
            ("unavailable", "0"),
            ("requires_sign_in", "null"),
            ("status", "3"),
            ("renewal_state", "false"),
            ("priority", "\"high\""),
            ("priority", "1.5"),
            ("access_token_expires_at", "\"tomorrow\""),
            ("access_token_expires_at", "1797435600"),
            ("email", "\"sem-arroba\""),
            ("email", "\"@example.com\""),
            ("email", "\"ana@\""),
            ("name", "\"\""),
            ("cooldowns", "{}"),
            ("cooldowns", "null"),
            ("cooldowns", "[{\"scope\": \"model\", \"model_key\": \"claude-opus-5\"}]"),
            ("cooldowns", "[{\"scope\": \"model\", \"retry_at\": \"2026-12-16T15:40:00Z\"}]"),
            ("cooldowns", "[{\"scope\": \"model\", \"model_key\": \"m\", \"retry_at\": \"soon\"}]"),
            ("cooldowns", "[{\"model_key\": \"m\", \"retry_at\": \"2026-12-16T15:40:00Z\"}]"),
            ("quota", "[]"),
            ("quota", "{}"),
            ("quota", "{\"signals\": []}"),
            ("quota", "{\"signals\": {}, \"observed_at\": \"yesterday\"}"),
            ("model_quotas", "[]"),
            ("model_quotas", "{\"claude-opus-5\": {\"observed_at\": \"2026-12-16T11:45:00Z\"}}"),
        ]
    )
    func accountWithMistypedContractFieldIsUnreadable(field: String, value: String) throws {
        let body = listingBody(
            accountJSON(replacing: [field: value]),
            accountJSON(name: "claude-bruno@example.org", email: "bruno@example.org")
        )
        let listing = try listing(body)

        #expect(listing.unreadableAccountCount == 1)
        #expect(listing.accounts.map(\.maskedAddress) == ["b…@example.org"])
    }

    @Test("uma entrada de files que não é uma conta sai como ilegível")
    func nonObjectEntryIsUnreadable() throws {
        let listing = try listing(listingBody("17", "\"claude\"", "null", accountJSON()))

        #expect(listing.unreadableAccountCount == 3)
        #expect(listing.accounts.count == 1)
    }

    @Test("os campos opcionais do contrato podem faltar: a expiração do token, a prioridade e as medições por modelo")
    func optionalContractFieldsMayBeMissing() throws {
        let body = listingBody(accountJSON(removing: ["access_token_expires_at", "priority", "model_quotas"]))
        let listing = try listing(body)

        #expect(listing.unreadableAccountCount == 0)
        #expect(listing.accounts.map(\.state) == [.active])
    }

    @Test(
        "uma resposta sem files sai como resposta que a app não conhece",
        arguments: [
            "{\"observed_at\": \"2026-12-16T12:00:00Z\"}",
            "{\"files\": null}",
            "{\"files\": {}}",
            "{\"error\": \"invalid management key\"}",
            "[]",
            "\"files\"",
            "<html>502 Bad Gateway</html>",
            "",
        ]
    )
    func answerWithoutFilesIsUnknown(body: String) {
        #expect(decode(Data(body.utf8)) == .unknownAnswer)
    }

    @Test("uma resposta com files vazio é uma listagem sem contas")
    func emptyFilesIsAnEmptyListing() throws {
        let listing = try listing(Data("{\"files\": []}".utf8))

        #expect(listing.accounts.isEmpty)
        #expect(listing.unreadableAccountCount == 0)
    }

    // MARK: A versão

    @Test(
        "a versão do CLIProxyAPI lê-se do cabeçalho, sem distinguir maiúsculas no nome",
        arguments: ["X-CPA-VERSION", "x-cpa-version", "X-Cpa-Version"]
    )
    func versionComesFromTheHeader(header: String) {
        let answer = ListingDecoder.decode(
            body: Data("{\"files\": []}".utf8), headers: [header: "8.1.27"], pool: .personal, now: listingNow
        )

        guard case .listing(let listing) = answer else {
            Issue.record("A resposta devia ser uma listagem")
            return
        }
        #expect(listing.version == CPAVersion(major: 8, minor: 1, patch: 27))
        #expect(listing.version?.description == "8.1.27")
    }

    @Test("a versão aceita o «v» inicial e os espaços à volta")
    func versionAcceptsLeadingV() throws {
        #expect(try listing(Data("{\"files\": []}".utf8), version: " v8.0.48 ").version == CPAVersion(major: 8, minor: 0, patch: 48))
    }

    @Test(
        "uma versão em falta e uma versão numa forma que a app não sabe ler são o mesmo caso: versão desconhecida",
        arguments: [nil, "", "dev", "8", "8.1", "8.1.x", "8.1.27.4", "8.1.27-rc1", "-8.1.27", "8.1.+27", "٨.١.٢٧"] as [String?]
    )
    func missingAndUnparsableVersionsAreUnknown(version: String?) throws {
        let listing = try listing(listingFixture("pool"), version: version)

        #expect(listing.version == nil)
        // Lê-se pela forma, como os outros.
        #expect(listing.accounts.count == 3)
    }
}
