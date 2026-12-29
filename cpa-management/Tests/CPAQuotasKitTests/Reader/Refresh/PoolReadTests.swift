import Foundation
import Testing

@testable import CPAQuotasKit

/// Lê o Work com a resposta dada, com os outros dois pools lidos.
private func readWork(_ answer: FakeAnswer, at now: Date = listingNow) async -> PoolRead? {
    let (reader, transport, _) = readerWithThreePools()
    transport.answer(.work, with: answer)
    return await reader.refresh(at: now).reads[.work]
}

@Suite("Como cada pool foi lido")
struct PoolReadTests {
    @Test("Um pool de que vieram todas as contas foi lido")
    func read() async throws {
        let read = await readWork(.listing(oneAccountBody()))

        guard case .read(let listing) = read else {
            Issue.record("esperava um pool lido, veio \(String(describing: read?.status))")
            return
        }
        #expect(listing.pool == .work)
        #expect(listing.accounts.map(\.maskedAddress) == ["a…@example.com"])
        #expect(listing.version == CPAVersion(major: 8, minor: 1, patch: 27))
        #expect(!listing.unknownVersion)
    }

    @Test("Um pool com uma conta ilegível respondeu em parte, e o que veio continua válido")
    func partialWithUnreadableAccount() async {
        let body = listingBody(accountJSON(), accountJSON(name: "claude-rui@example.com", removing: ["status"]))

        let read = await readWork(.listing(body))

        #expect(read?.status == .partial)
        #expect(read?.listing?.accounts.count == 1)
        #expect(read?.listing?.unreadableAccountCount == 1)
    }

    @Test("Um pool com uma conta de estado desconhecido respondeu em parte")
    func partialWithUnknownState() async {
        let body = listingBody(accountJSON(replacing: ["status": "\"hibernating\""]))

        let read = await readWork(.listing(body))

        #expect(read?.status == .partial)
        #expect(read?.listing?.accounts.map(\.state) == [.unknown])
    }

    @Test(
        "Um pool que não responde, quando outro foi lido, deixou de responder",
        arguments: [
            (FakeAnswer.failure(.timedOut), NoAnswer.timedOut),
            (.failure(.noConnection), .noConnection),
            (.status(500), .serverError),
            (.status(503), .serverError),
        ]
    )
    func unreachable(answer: FakeAnswer, cause: NoAnswer) async {
        let read = await readWork(answer)

        #expect(read == .unreachable(cause))
    }

    @Test(
        "Um pool sem acesso diz a razão",
        arguments: [
            (FakeAnswer.status(401, body: #"{"error": "invalid management key"}"#), NoAccessReason.keyRejected),
            (.status(403, body: #"{"error": "remote management disabled"}"#), .managementAPIOff),
            (.status(403, body: #"{"error": "remote management key not set"}"#), .managementAPIOff),
            (.status(404, body: "404 page not found"), .managementAPIOff),
            (.listing(oneAccountBody(), version: "8.0.47"), .oldVersion),
            (.listing(Data(#"{"auth-dir": "x"}"#.utf8), version: "7.9.0"), .oldVersion),
            (.listing(Data(#"{"accounts": []}"#.utf8)), .unexpectedResponse),
            (.listing(Data("<html></html>".utf8)), .unexpectedResponse),
            (.status(418), .unexpectedResponse),
        ]
    )
    func noAccess(answer: FakeAnswer, reason: NoAccessReason) async {
        let read = await readWork(answer)

        #expect(read == .noAccess(reason))
    }

    @Test("Um pool sem chave está sem acesso")
    func noAccessWithoutKey() async {
        let keychain = FakeKeychain([.personal: "fake-key-personal", .studio: "fake-key-studio"])
        let (reader, _, _) = readerWithThreePools(keychain: keychain)

        let refresh = await reader.refresh(at: listingNow)

        #expect(refresh.reads[.work] == .noAccess(.noKey))
    }

    @Test(
        "Um pool que bloqueou o Mac diz até quando",
        arguments: [
            ("IP banned due to too many failed attempts. Try again in 29m58s", 29 * 60 + 58.0),
            (#"{"error": "IP banned due to too many failed attempts. Try again in 1h0m0s"}"#, 3600.0),
            ("IP banned due to too many failed attempts. Try again in 12.25s", 13.0),
            ("IP banned due to too many failed attempts. Try again in 850ms", 1.0),
            ("IP banned due to too many failed attempts. Try again in 420µs", 1.0),
            // Sem uma duração que se leia vale o bloqueio do CLIProxyAPI: 30 minutos.
            ("IP banned due to too many failed attempts.", 1800.0),
        ]
    )
    func blocked(body: String, seconds: TimeInterval) async {
        let read = await readWork(.status(403, body: body))

        #expect(read == .noAccess(.blocked(until: listingNow.addingTimeInterval(seconds))))
    }

    @Test("A versão mínima que a app lê é a 8.0.48")
    func minimumVersion() async {
        #expect(CPAVersion.minimumReadable == CPAVersion(major: 8, minor: 0, patch: 48))
        #expect(await readWork(.listing(oneAccountBody(), version: "8.0.48"))?.status == .read)
    }

    @Test(
        "Um pool lido que não diz a versão, ou a diz numa forma que a app não sabe ler, é de versão desconhecida",
        arguments: [nil, "dev", "8.1"] as [String?]
    )
    func unknownVersion(version: String?) async {
        let read = await readWork(.listing(oneAccountBody(), version: version))

        #expect(read?.status == .read)
        #expect(read?.listing?.unknownVersion == true)
        #expect(read?.listing?.accounts.count == 1)
    }

    @Test("A leitura de um só pool diz como esse pool foi lido")
    func singlePoolRead() async {
        let (reader, transport, _) = readerWithThreePools()

        #expect(await reader.read(.work, at: listingNow).listing?.accounts.count == 1)
        // Sem outro pool lido não há pool que deixou de responder: a leitura falhou.
        transport.answer(.work, with: .failure(.timedOut))
        #expect(await reader.read(.work, at: listingNow) == .failed(.timedOut))
        transport.answer(.work, with: .status(401))
        #expect(await reader.read(.work, at: listingNow) == .noAccess(.keyRejected))
    }
}

@Suite("A consulta falhada e a consulta incompleta")
struct RefreshOutcomeTests {
    private func refresh(_ answers: [Pool: FakeAnswer], keys: [Pool: String] = FakeKeychain.allKeys) async -> Refresh {
        let reader = ManagementReader(transport: FakeTransport(answers), keychain: FakeKeychain(keys))
        return await reader.refresh(at: listingNow)
    }

    @Test("Com os três pools lidos a consulta não falhou nem está incompleta")
    func complete() async {
        let (reader, _, _) = readerWithThreePools()

        let refresh = await reader.refresh(at: listingNow)

        #expect(refresh.failure == nil)
        #expect(!refresh.incomplete)
        #expect(Set(refresh.reads.keys) == Set(Pool.allCases))
    }

    @Test("Uma consulta incompleta mantém válido o que veio de cada pool")
    func incompleteKeepsWhatCame() async {
        let refresh = await refresh([
            .personal: .listing(oneAccountBody()),
            .work: .failure(.timedOut),
            .studio: .status(401),
        ])

        #expect(refresh.failure == nil)
        #expect(refresh.incomplete)
        #expect(refresh.reads[.personal]?.listing?.accounts.count == 1)
        #expect(refresh.reads[.work] == .unreachable(.timedOut))
        #expect(refresh.reads[.studio] == .noAccess(.keyRejected))
    }

    @Test("Um só pool lido em parte chega para a consulta não ser falhada")
    func partialPoolIsNotAFailure() async {
        let refresh = await refresh([
            .work: .listing(listingBody(accountJSON(replacing: ["status": "\"hibernating\""])))
        ])

        #expect(refresh.failure == nil)
        #expect(refresh.incomplete)
    }

    @Test(
        "Uma consulta em que nenhum pool foi lido é uma consulta falhada, com a sua razão",
        arguments: [
            ([FakeAnswer.failure(.noConnection), .failure(.noConnection), .failure(.noConnection)], RefreshFailure.noConnection),
            ([.failure(.timedOut), .failure(.timedOut), .failure(.timedOut)], .timedOut),
            ([.listing(Data("{}".utf8)), .listing(Data("{}".utf8)), .listing(Data("{}".utf8))], .unexpectedFormat),
            ([.status(401), .status(401), .status(401)], .noKeys),
            // Razões diferentes: sem ligação, depois tempo esgotado, depois formato inesperado.
            ([.status(500), .failure(.timedOut), .status(404)], .noConnection),
            ([.failure(.timedOut), .status(404), .status(401)], .timedOut),
            ([.status(404), .status(401), .listing(oneAccountBody(), version: "8.0.1")], .unexpectedFormat),
        ]
    )
    func failed(answers: [FakeAnswer], reason: RefreshFailure) async {
        let refresh = await refresh(Dictionary(uniqueKeysWithValues: zip(Pool.allCases, answers)))

        #expect(refresh.failure == reason)
        #expect(!refresh.incomplete)
        #expect(refresh.reads.isEmpty)
    }

    @Test("Numa consulta falhada nenhum pool é um pool que deixou de responder: cada um traz o que o seu pedido deu")
    func failedRefreshHasNoUnreachablePool() async {
        let refresh = await refresh([.personal: .failure(.timedOut), .work: .status(500), .studio: .status(401)])

        #expect(
            refresh
                == .failed(
                    .noConnection,
                    attempts: [
                        .personal: .failed(.timedOut), .work: .failed(.serverError),
                        .studio: .noAccess(.keyRejected),
                    ]))
    }

    @Test("Sem nenhuma chave guardada a consulta falha por falta de chaves, sem nenhum pedido")
    func failedWithoutKeys() async {
        let transport = FakeTransport()
        let reader = ManagementReader(transport: transport, keychain: FakeKeychain([:]))

        let refresh = await reader.refresh(at: listingNow)

        let noKey = Dictionary(uniqueKeysWithValues: Pool.allCases.map { ($0, PoolReadAttempt.noAccess(.noKey)) })
        #expect(refresh == .failed(.noKeys, attempts: noKey))
        #expect(transport.requests.isEmpty)
    }
}
