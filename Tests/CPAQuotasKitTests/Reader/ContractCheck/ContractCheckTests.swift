import Foundation
import Testing

@testable import CPAQuotasKit

// A verificação do contrato, com um transporte e um Keychain falsos. Nenhum
// teste lê o Keychain real nem chama um pool.

/// Corre a verificação sobre as respostas dadas.
private func verify(
    _ answers: [Pool: FakeAnswer],
    keys: [Pool: String] = FakeKeychain.allKeys
) async -> (report: ContractReport, transport: FakeTransport) {
    let transport = FakeTransport(answers)
    let report = await ContractCheck.run(transport: transport, keychain: FakeKeychain(keys), at: listingNow)
    return (report, transport)
}

/// Os três pools a responder com uma conta que confere, e um deles trocado.
private func threePools(_ pool: Pool? = nil, _ answer: FakeAnswer? = nil) -> [Pool: FakeAnswer] {
    var answers: [Pool: FakeAnswer] = [
        .personal: .listing(oneAccountBody()),
        .work: .listing(oneAccountBody()),
        .studio: .listing(oneAccountBody()),
    ]
    if let pool { answers[pool] = answer }
    return answers
}

extension ContractReport {
    fileprivate func outcome(of pool: Pool) -> PoolContractCheck.Outcome? {
        pools.first { $0.pool == pool }?.outcome
    }

    /// Os campos em que um pool falhou o contrato.
    fileprivate func failedFields(of pool: Pool) -> [String] {
        guard case .fails(let mismatches) = outcome(of: pool) else { return [] }
        return mismatches.map(\.field)
    }

    fileprivate var text: String { lines.joined(separator: "\n") }
}

@Suite("A verificação do contrato")
struct ContractCheckTests {
    // MARK: Os cinco pools do critério

    @Test("Três pools que conferem passam, e a verificação sai com 0")
    func poolsThatConformPass() async {
        let (report, transport) = await verify(threePools())

        #expect(report.pools.map(\.pool) == [.personal, .work, .studio])
        #expect(report.pools.allSatisfy { $0.outcome == .conforms })
        #expect(report.passed)
        #expect(report.exitCode == 0)
        // Um pedido por pool: a listagem das contas, com a chave desse pool.
        #expect(transport.requests.count == 3)
        #expect(transport.requests.allSatisfy { $0.method == .get && $0.path == "/v8/management/credentials" })
        #expect(transport.requests(to: .work).first?.headers == ["Authorization": "Bearer fake-key-work"])
    }

    @Test("Um pool que foi lido e falha o contrato faz a verificação sair com 1")
    func aPoolThatFailsTheContractFailsTheVerification() async {
        let body = listingBody(accountJSON(replacing: ["cooldowns": "null"]))

        let (report, _) = await verify(threePools(.work, .listing(body)))

        #expect(
            report.outcome(of: .work)
                == .fails([ContractMismatch(field: "files[].cooldowns", expected: "array", found: "null")]))
        #expect(report.outcome(of: .personal) == .conforms)
        #expect(!report.passed)
        #expect(report.exitCode == 1)
        #expect(report.lines.contains("Work: contract FAILED"))
        #expect(report.lines.contains("  mismatch: files[].cooldowns: expected array, found null"))
        #expect(report.lines.last == "Contract verification failed: Work")
    }

    @Test("Um pool sem chave dá só um aviso, e não se lhe pede nada")
    func aPoolWithoutAKeyOnlyWarns() async {
        let (report, transport) = await verify(
            threePools(), keys: [.personal: "fake-key-personal", .studio: "fake-key-studio"])

        #expect(report.outcome(of: .work) == .notRead(.noAccess(.noKey)))
        #expect(report.exitCode == 0)
        #expect(transport.requests(to: .work).isEmpty)
        #expect(report.lines.contains("  warning: no management key stored for Work; run the keys script"))
    }

    @Test(
        "Um pool que não responde dá só um aviso",
        arguments: [
            (FakeAnswer.failure(.noConnection), NoAnswer.noConnection),
            (FakeAnswer.failure(.timedOut), NoAnswer.timedOut),
            (FakeAnswer.status(503), NoAnswer.serverError),
        ])
    func aPoolThatDoesNotAnswerOnlyWarns(answer: FakeAnswer, expected: NoAnswer) async {
        let (report, _) = await verify(threePools(.studio, answer))

        #expect(report.outcome(of: .studio) == .notRead(.noAnswer(expected)))
        #expect(report.passed)
        #expect(report.exitCode == 0)
        #expect(report.lines.contains("Studio: not read"))
    }

    @Test(
        "Um pool que confere e não diz a versão, ou a diz numa forma que a app não lê, avisa e passa",
        arguments: [nil, "latest", "8.1", ""] as [String?])
    func aPoolWithoutAVersionWarnsAndPasses(version: String?) async {
        let (report, _) = await verify(threePools(.work, .listing(oneAccountBody(), version: version)))

        #expect(report.outcome(of: .work) == .unknownVersion)
        #expect(report.passed)
        #expect(report.exitCode == 0)
        // O aviso diz o pool, que não veio versão e que as ações ficam indisponíveis nele.
        #expect(
            report.lines.contains(
                "  warning: Work gave no CLIProxyAPI version; actions with effect will be unavailable in Work"))
    }

    @Test("Com um pool a falhar, os avisos dos outros não o escondem")
    func warningsDoNotHideAFailure() async {
        var answers = threePools(.personal, .listing(oneAccountBody(), version: nil))
        answers[.work] = .failure(.noConnection)
        answers[.studio] = .listing(Data("{}".utf8))

        let (report, _) = await verify(answers)

        #expect(report.outcome(of: .personal) == .unknownVersion)
        #expect(report.outcome(of: .work) == .notRead(.noAnswer(.noConnection)))
        #expect(report.failedFields(of: .studio) == ["files"])
        #expect(report.exitCode == 1)
    }

    @Test("Sem nenhum pool lido não há contrato falhado: só avisos")
    func withNoPoolReadThereAreOnlyWarnings() async {
        let (report, transport) = await verify([:], keys: [:])

        #expect(report.pools.allSatisfy { $0.outcome == .notRead(.noAccess(.noKey)) })
        #expect(report.exitCode == 0)
        #expect(transport.requests.isEmpty)
    }

    // MARK: O pool que respondeu sem ser lido

    @Test(
        "Um pool que respondeu sem dar a listagem não foi lido: avisa",
        arguments: [
            (FakeAnswer.status(401), NoAccessReason.keyRejected),
            (FakeAnswer.status(404), NoAccessReason.managementAPIOff),
            (FakeAnswer.status(403), NoAccessReason.managementAPIOff),
            (FakeAnswer.status(302), NoAccessReason.unexpectedResponse),
        ])
    func aPoolThatAnsweredWithoutTheListingWarns(answer: FakeAnswer, reason: NoAccessReason) async {
        let (report, _) = await verify(threePools(.personal, answer))

        #expect(report.outcome(of: .personal) == .notRead(.noAccess(reason)))
        #expect(report.exitCode == 0)
    }

    @Test("Um pool que bloqueou o Mac avisa, sem dizer até quando")
    func aPoolThatBlockedTheMacWarns() async {
        let notice = "IP banned due to too many failed attempts. Try again in 29m58s"

        let (report, _) = await verify(threePools(.work, .status(403, body: notice)))

        #expect(report.outcome(of: .work) == .notRead(.noAccess(.blocked(until: listingNow.addingTimeInterval(1798)))))
        #expect(report.lines.contains("  warning: Work blocked this Mac after failed authentications"))
    }

    // MARK: A versão

    @Test("Um pool abaixo da versão mínima falha o contrato")
    func anOldVersionFailsTheContract() async {
        let (report, _) = await verify(threePools(.work, .listing(oneAccountBody(), version: "8.0.47")))

        #expect(report.failedFields(of: .work) == ["X-CPA-VERSION"])
        #expect(report.exitCode == 1)
    }

    @Test("A versão mínima confere, com ou sem «v», e o nome do cabeçalho não distingue maiúsculas")
    func theMinimumVersionConforms() async {
        var answers = threePools(.work, .listing(oneAccountBody(), version: "v8.0.48"))
        answers[.personal] = .response(status: 200, headers: ["x-cpa-version": "8.0.53"], body: oneAccountBody())

        let (report, _) = await verify(answers)

        #expect(report.outcome(of: .work) == .conforms)
        #expect(report.outcome(of: .personal) == .conforms)
    }

    // MARK: Os nomes e os tipos

    @Test(
        "Um campo do contrato com outro tipo falha no seu nome",
        arguments: [
            ("id", "5", "files[].id"),
            ("name", "\"\"", "files[].name"),
            ("email", "\"not-an-address\"", "files[].email"),
            ("status", "1", "files[].status"),
            ("disabled", "\"false\"", "files[].disabled"),
            ("unavailable", "0", "files[].unavailable"),
            ("requires_sign_in", "null", "files[].requires_sign_in"),
            ("renewal_state", "false", "files[].renewal_state"),
            ("access_token_expires_at", "\"tomorrow\"", "files[].access_token_expires_at"),
            ("access_token_expires_at", "1797422400", "files[].access_token_expires_at"),
            ("priority", "\"1\"", "files[].priority"),
            ("priority", "1.5", "files[].priority"),
            ("cooldowns", "{}", "files[].cooldowns"),
            ("cooldowns", "[3]", "files[].cooldowns[]"),
            ("cooldowns", "[{\"retry_at\": \"2026-12-16T19:30:00Z\"}]", "files[].cooldowns[].scope"),
            (
                "cooldowns", "[{\"scope\": \"model\", \"retry_at\": \"2026-12-16T19:30:00Z\"}]",
                "files[].cooldowns[].model_key"
            ),
            (
                "cooldowns", "[{\"scope\": \"account\", \"http_status\": \"429\", \"retry_at\": \"2026-12-16T19:30:00Z\"}]",
                "files[].cooldowns[].http_status"
            ),
            ("cooldowns", "[{\"scope\": \"account\", \"retry_at\": 1797422400}]", "files[].cooldowns[].retry_at"),
            ("quota", "[]", "files[].quota"),
            ("quota", "{}", "files[].quota.signals"),
            ("quota", "{\"signals\": []}", "files[].quota.signals"),
            ("quota", "{\"signals\": {\"x-any\": 3}}", "files[].quota.signals{}"),
            ("quota", "{\"observed_at\": 5, \"signals\": {}}", "files[].quota.observed_at"),
            ("model_quotas", "[]", "files[].model_quotas"),
            ("model_quotas", "{\"model-a\": 3}", "files[].model_quotas{}"),
            ("model_quotas", "{\"model-a\": {\"observed_at\": \"2026-12-16T11:30:00Z\"}}", "files[].model_quotas{}.signals"),
        ])
    func aFieldOfAnotherTypeFailsUnderItsName(field: String, value: String, expected: String) async {
        let body = listingBody(accountJSON(), accountJSON(name: "claude-bruno@example.org", replacing: [field: value]))

        let (report, _) = await verify(threePools(.work, .listing(body)))

        #expect(report.failedFields(of: .work) == [expected])
        #expect(report.exitCode == 1)
    }

    @Test(
        "Um campo obrigatório em falta falha no seu nome",
        arguments: [
            "id", "name", "email", "status", "disabled", "unavailable", "requires_sign_in", "renewal_state",
            "cooldowns", "quota",
        ])
    func aMissingRequiredFieldFails(field: String) async {
        let body = listingBody(accountJSON(removing: [field]))

        let (report, _) = await verify(threePools(.personal, .listing(body)))

        #expect(
            report.outcome(of: .personal)
                == .fails([ContractMismatch(field: "files[].\(field)", expected: Self.types[field]!, found: "absent")]))
    }

    private static let types: [String: String] = [
        "id": "string", "name": "non-empty string", "email": "address", "status": "string",
        "disabled": "boolean", "unavailable": "boolean", "requires_sign_in": "boolean",
        "renewal_state": "string", "cooldowns": "array", "quota": "object",
    ]

    @Test("O que o contrato deixa faltar, ou vir a mais, confere")
    func whatTheContractToleratesConforms() async {
        let body = listingBody(
            // Sem prioridade, sem expiração do token e com campos a mais.
            accountJSON(
                replacing: ["status": "\"brand_new\"", "extra": "{\"anything\": [1, 2]}", "model_quotas": "null"],
                removing: ["priority", "access_token_expires_at"]),
            // Uma conta de outro provider não se lê, seja qual for a sua forma.
            "{\"provider\": \"gemini\", \"id\": 7}",
            accountJSON(
                name: "codex-carla@example.com", provider: "codex", email: "carla@example.com",
                replacing: [
                    "cooldowns":
                        "[{\"scope\": \"model\", \"model_key\": \"model-a\", \"http_status\": 429, \"retry_at\": \"2026-12-16T19:30:00.250Z\"}]",
                    "model_quotas": "{\"model-a\": {\"observed_at\": \"2026-12-16T11:30:00Z\", \"signals\": {}}}",
                ])
        )

        let (report, _) = await verify(threePools(.work, .listing(body)))

        #expect(report.outcome(of: .work) == .conforms)
    }

    @Test("Um pool sem contas Claude nem Codex confere: não há campos por conferir")
    func aPoolWithoutAccountsConforms() async {
        let (report, _) = await verify(threePools(.work, .listing(Data("{\"files\": []}".utf8))))

        #expect(report.outcome(of: .work) == .conforms)
    }

    @Test(
        "Uma resposta que não é a listagem falha o contrato",
        arguments: [
            ("not json", "body"),
            ("[]", "body"),
            ("{\"accounts\": []}", "files"),
            ("{\"files\": {}}", "files"),
            ("{\"files\": [3]}", "files[]"),
            ("{\"files\": [{\"id\": \"a\"}]}", "files[].provider"),
        ])
    func anAnswerThatIsNotTheListingFails(body: String, field: String) async {
        let (report, _) = await verify(threePools(.work, .listing(Data(body.utf8))))

        #expect(report.failedFields(of: .work) == [field])
    }

    // MARK: Os cabeçalhos do provider

    @Test("Os cabeçalhos das janelas conferem na forma que o leitor lê")
    func theWindowHeadersConformInTheFormTheReaderReads() async {
        let claude = accountJSON(replacing: [
            "quota": """
            {"observed_at": "2026-12-16T11:30:00Z", "signals": {
              "Anthropic-Ratelimit-Unified-Status": "allowed",
              "Anthropic-Ratelimit-Unified-5h-Utilization": "0.21",
              "Anthropic-Ratelimit-Unified-5h-Reset": "1797429600",
              "anthropic-ratelimit-unified-new-utilization": "0.5"}}
            """
        ])
        let codex = accountJSON(
            name: "codex-carla@example.com", provider: "codex", email: "carla@example.com",
            replacing: [
                "quota": """
                {"observed_at": "2026-12-16T11:30:00Z", "signals": {
                  "X-Codex-Primary-Used-Percent": "12.5",
                  "X-Codex-Primary-Reset-At": "1797429600",
                  "X-Codex-Primary-Window-Minutes": "300"}}
                """
            ])

        let (report, _) = await verify(threePools(.work, .listing(listingBody(claude, codex))))

        #expect(report.outcome(of: .work) == .conforms)
    }

    @Test(
        "Um cabeçalho de janela noutra forma falha o contrato: a janela ficava sem medição, sem erro",
        arguments: [
            (
                "codex", "\"X-Codex-Primary-Used-Percent\": \"12.5\", \"X-Codex-Primary-Reset-At\": \"2026-12-23T12:00:00Z\", \"X-Codex-Primary-Window-Minutes\": \"300\"",
                "files[].quota.signals[x-codex-primary-reset-at]"
            ),
            (
                "codex", "\"X-Codex-Primary-Used-Percent\": \"12.5\", \"X-Codex-Primary-Window-Minutes\": \"300\"",
                "files[].quota.signals[x-codex-primary-reset-at]"
            ),
            (
                "codex", "\"X-Codex-Secondary-Used-Percent\": \"12.5\", \"X-Codex-Secondary-Reset-At\": \"1797429600\", \"X-Codex-Secondary-Window-Minutes\": \"7 days\"",
                "files[].quota.signals[x-codex-secondary-window-minutes]"
            ),
            (
                "codex", "\"X-Codex-Primary-Used-Percent\": \"low\", \"X-Codex-Primary-Reset-At\": \"1797429600\", \"X-Codex-Primary-Window-Minutes\": \"300\"",
                "files[].quota.signals[x-codex-primary-used-percent]"
            ),
            (
                "claude", "\"Anthropic-Ratelimit-Unified-7d-Utilization\": \"38%\", \"Anthropic-Ratelimit-Unified-7d-Reset\": \"1797429600\"",
                "files[].quota.signals[anthropic-ratelimit-unified-7d-utilization]"
            ),
            (
                "claude", "\"Anthropic-Ratelimit-Unified-7d-Utilization\": \"0.38\", \"Anthropic-Ratelimit-Unified-7d-Reset\": \"1797429600.5\"",
                "files[].quota.signals[anthropic-ratelimit-unified-7d-reset]"
            ),
            (
                "claude", "\"Anthropic-Ratelimit-Unified-5h-Utilization\": \"0.38\"",
                "files[].quota.signals[anthropic-ratelimit-unified-5h-reset]"
            ),
        ])
    func aWindowHeaderInAnotherFormFails(provider: String, signals: String, expected: String) async {
        let account = accountJSON(
            name: "\(provider)-ana@example.com", provider: provider,
            replacing: ["quota": "{\"observed_at\": \"2026-12-16T11:30:00Z\", \"signals\": {\(signals)}}"])

        let (report, _) = await verify(threePools(.work, .listing(listingBody(account))))

        #expect(report.failedFields(of: .work) == [expected])
    }

    @Test(
        "Uma janela Codex de 0 minutos não é janela: confere sem hora de reposição, e regista-se como ignorada",
        arguments: ["quota", "model_quotas"])
    func aCodexWindowOfZeroMinutesIsIgnored(group: String) async throws {
        let signals =
            "{\"observed_at\": \"2026-12-16T11:30:00Z\", \"signals\": {\"X-Codex-Primary-Used-Percent\": \"12.5\", \"X-Codex-Primary-Reset-At\": \"1797429600\", \"X-Codex-Primary-Window-Minutes\": \"300\", \"X-Codex-Secondary-Used-Percent\": \"0\", \"X-Codex-Secondary-Window-Minutes\": \"0\"}}"
        let body = listingBody(
            accountJSON(
                name: "codex-carla@example.com", provider: "codex", email: "carla@example.com",
                replacing: [group: group == "quota" ? signals : "{\"model-a\": \(signals)}"]))

        let (report, _) = await verify(threePools(.work, .listing(body)))

        #expect(report.outcome(of: .work) == .conforms)
        let path = group == "quota" ? "files[].quota.signals" : "files[].model_quotas{}.signals"
        #expect(report.lines.contains("  \(path)[x-codex-secondary]: ignored window (0 minutes)"))
        #expect(!report.lines.contains { $0.contains("\(path)[x-codex-secondary-reset-at]") })
        // O leitor também a ignora, e lê a conta.
        #expect(try listing(body).unreadableAccountCount == 0)
    }

    @Test(
        "Uma janela Codex com minutos e sem hora de reposição falha o contrato, na conta e num modelo",
        arguments: ["quota", "model_quotas"])
    func aCodexWindowWithMinutesNeedsItsReset(group: String) async {
        let signals =
            "{\"observed_at\": \"2026-12-16T11:30:00Z\", \"signals\": {\"X-Codex-Secondary-Used-Percent\": \"0\", \"X-Codex-Secondary-Window-Minutes\": \"10080\"}}"
        let body = listingBody(
            accountJSON(
                name: "codex-carla@example.com", provider: "codex", email: "carla@example.com",
                replacing: [group: group == "quota" ? signals : "{\"model-a\": \(signals)}"]))

        let (report, _) = await verify(threePools(.work, .listing(body)))

        let path = group == "quota" ? "files[].quota.signals" : "files[].model_quotas{}.signals"
        #expect(report.failedFields(of: .work) == ["\(path)[x-codex-secondary-reset-at]"])
    }

    @Test("O nome de uma janela que a app não conhece é texto do pool: não se imprime")
    func anUnknownWindowNameIsNotPrinted() async {
        let account = accountJSON(replacing: [
            "quota":
                "{\"observed_at\": \"2026-12-16T11:30:00Z\", \"signals\": {\"Anthropic-Ratelimit-Unified-Secret_Window-Utilization\": \"high\", \"Anthropic-Ratelimit-Unified-Secret_Window-Reset\": \"soon\"}}"
        ])

        let (report, _) = await verify(threePools(.work, .listing(listingBody(account))))

        #expect(
            report.failedFields(of: .work) == [
                "files[].quota.signals[anthropic-ratelimit-unified-<other>-utilization]",
                "files[].quota.signals[anthropic-ratelimit-unified-<other>-reset]",
            ])
        #expect(!report.text.lowercased().contains("secret_window"))
    }

    @Test("Sem hora de observação o leitor não lê os cabeçalhos do grupo, e a verificação não os confere")
    func headersOfAGroupWithoutObservationTimeAreNotChecked() async throws {
        let body = listingBody(
            accountJSON(
                name: "codex-carla@example.com", provider: "codex", email: "carla@example.com",
                replacing: ["quota": "{\"signals\": {\"X-Codex-Primary-Used-Percent\": \"low\"}}"]))

        let (report, _) = await verify(threePools(.work, .listing(body)))

        #expect(report.outcome(of: .work) == .conforms)
        #expect(try listing(body).unreadableAccountCount == 0)
    }

    @Test("Os cabeçalhos de um modelo conferem-se como os da conta")
    func modelQuotaHeadersAreCheckedToo() async {
        let account = accountJSON(replacing: [
            "model_quotas":
                "{\"model-a\": {\"observed_at\": \"2026-12-16T11:30:00Z\", \"signals\": {\"Anthropic-Ratelimit-Unified-7d_oi-Utilization\": \"0.4\", \"Anthropic-Ratelimit-Unified-7d_oi-Reset\": \"soon\"}}}"
        ])

        let (report, _) = await verify(threePools(.work, .listing(listingBody(account))))

        #expect(report.failedFields(of: .work) == ["files[].model_quotas{}.signals[anthropic-ratelimit-unified-7d_oi-reset]"])
    }

    // MARK: O que se imprime

    @Test("Imprime só nomes e tipos: nenhum valor de um pool, nem a chave")
    func printsOnlyNamesAndTypes() async {
        let account = accountJSON(
            name: "claude-ana@example.com", email: "ana@example.com",
            replacing: [
                "status": "\"secret-status\"",
                "priority": "4711",
                "cooldowns":
                    "[{\"scope\": \"model\", \"model_key\": \"secret-model\", \"http_status\": 429, \"retry_at\": \"2026-12-16T19:30:00Z\"}]",
                "quota":
                    "{\"observed_at\": \"2026-12-16T11:30:00Z\", \"signals\": {\"Anthropic-Ratelimit-Unified-5h-Utilization\": \"0.2718\", \"Anthropic-Ratelimit-Unified-5h-Reset\": \"1797429600\"}}",
                "model_quotas": "{\"secret-model\": {\"signals\": {}}}",
            ])
        var answers = threePools(.work, .listing(listingBody(account), version: "8.1.27"))
        answers[.personal] = .listing(listingBody(accountJSON(replacing: ["email": "\"broken-address\""])))

        let (report, _) = await verify(answers)

        let text = report.text
        for value in [
            "ana@", "example.com", "claude-ana", "secret", "4711", "429", "2026", "0.2718", "1797429600", "8.1.27",
            "fake-key", "Bearer", "broken-address", "renewal_verified", "active",
        ] {
            #expect(!text.contains(value), "a verificação imprimiu «\(value)»")
        }
        // E diz os nomes e os tipos do que leu.
        #expect(report.lines.contains("  X-CPA-VERSION: version"))
        #expect(report.lines.contains("  files[].email: address"))
        #expect(report.lines.contains("  files[].priority: integer"))
        #expect(report.lines.contains("  files[].cooldowns[].retry_at: timestamp"))
        #expect(report.lines.contains("  files[].quota.signals[anthropic-ratelimit-unified-5h-utilization]: number"))
        #expect(report.lines.contains("  mismatch: files[].email: expected address, found string that is not an address"))
    }

    @Test("Um campo que vem com tipos diferentes diz os tipos todos")
    func aFieldSeenWithSeveralTypesNamesThemAll() async {
        let body = listingBody(accountJSON(), accountJSON(name: "claude-bruno@example.org", removing: ["priority"]))

        let (report, _) = await verify(threePools(.work, .listing(body)))

        let work = report.pools.first { $0.pool == .work }
        #expect(work?.fields.first { $0.name == "files[].priority" }?.types == ["absent", "integer"])
    }

    // MARK: O acordo com o leitor

    @Test("Os dados fictícios da app conferem nos três pools")
    func theSampleDataConforms() async throws {
        let file = try #require(Bundle.module.url(forResource: "sample-normal", withExtension: "json", subdirectory: "Fixtures"))
        let transport = FixtureTransport(file: file, now: { listingNow })

        let report = await ContractCheck.run(transport: transport, keychain: FakeKeychain(), at: listingNow)

        #expect(report.pools.map(\.outcome) == [.conforms, .conforms, .conforms])
    }

    @Test("A resposta que o leitor lê por inteiro confere, e a que ele não lê falha")
    func theCheckAgreesWithTheReader() async throws {
        let whole = try listingFixture("pool")
        let broken = listingBody(accountJSON(), accountJSON(name: "claude-bruno@example.org", removing: ["quota"]))

        let (report, _) = await verify([.personal: .listing(whole), .work: .listing(broken)])

        #expect(try listing(whole).unreadableAccountCount == 0)
        #expect(report.outcome(of: .personal) == .conforms)
        #expect(try listing(broken).unreadableAccountCount == 1)
        #expect(report.failedFields(of: .work) == ["files[].quota"])
    }
}
