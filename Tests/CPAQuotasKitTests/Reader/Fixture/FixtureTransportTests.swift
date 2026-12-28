import Foundation
import Testing

@testable import CPAQuotasKit

/// Um ficheiro de dados fictícios numa pasta temporária, que o teste escreve e
/// volta a escrever.
private final class FixtureFile {
    let url = FileManager.default.temporaryDirectory
        .appendingPathComponent("cpa-quotas-fixture-\(UUID().uuidString).json")

    init(_ text: String? = nil) throws {
        if let text { try write(text) }
    }

    deinit { try? FileManager.default.removeItem(at: url) }

    func write(_ text: String) throws {
        try Data(text.utf8).write(to: url)
    }
}

private func request(to pool: Pool) -> ManagementRequest {
    ManagementRequest(
        pool: pool, method: .get, path: "/v8/management/credentials",
        headers: ["Authorization": "Bearer fake-key"], timeout: 5
    )
}

@Suite("O transporte dos dados fictícios")
struct FixtureTransportTests {
    @Test("Dá a cada pool a resposta que o ficheiro traz para ele")
    func answersEachPoolFromTheFile() async throws {
        let file = try FixtureFile(
            """
            {
              "personal": {"status": 200, "headers": {"X-CPA-VERSION": "8.1.27"}, "body": {"files": []}},
              "work": {"status": 401, "body": {"error": "invalid management key"}}
            }
            """)
        let transport = FixtureTransport(file: file.url, now: { listingNow })

        let personal = try await transport.send(request(to: .personal))
        #expect(personal.status == 200)
        #expect(personal.headers == ["X-CPA-VERSION": "8.1.27"])
        #expect(try JSONSerialization.jsonObject(with: personal.body) as? [String: [String]] == ["files": []])

        let work = try await transport.send(request(to: .work))
        #expect(work.status == 401)
        #expect(work.headers == [:])
    }

    @Test("Sem `status` a resposta é um 200, e um corpo de texto vai tal como está")
    func defaultsAndTextBody() async throws {
        let file = try FixtureFile(
            """
            {
              "personal": {"body": {"files": []}},
              "work": {"status": 403, "body": "IP banned due to too many failed attempts. Try again in 29m58s"}
            }
            """)
        let transport = FixtureTransport(file: file.url, now: { listingNow })

        #expect(try await transport.send(request(to: .personal)).status == 200)
        let work = try await transport.send(request(to: .work))
        #expect(
            String(decoding: work.body, as: UTF8.self)
                == "IP banned due to too many failed attempts. Try again in 29m58s")
    }

    @Test("O ficheiro é lido a cada pedido: trocar o conteúdo muda a resposta seguinte")
    func readsTheFileOnEveryRequest() async throws {
        let file = try FixtureFile(#"{"personal": {"status": 200}}"#)
        let transport = FixtureTransport(file: file.url, now: { listingNow })
        #expect(try await transport.send(request(to: .personal)).status == 200)

        try file.write(#"{"personal": {"status": 503}}"#)
        #expect(try await transport.send(request(to: .personal)).status == 503)
    }

    @Test("Um pool que não vem no ficheiro não responde: a ligação foi recusada")
    func aPoolMissingFromTheFileDoesNotAnswer() async throws {
        let file = try FixtureFile(#"{"personal": {"status": 200}}"#)
        let transport = FixtureTransport(file: file.url, now: { listingNow })
        await #expect(throws: TransportFailure.noConnection) {
            try await transport.send(request(to: .studio))
        }
    }

    @Test(
        "Um ficheiro que não se consegue ler deixa os pools sem resposta",
        arguments: [
            nil, "", "{ isto não é JSON", #"["personal"]"#, #"{"personal": 200}"#,
            #"{"personal": {"status": "200"}}"#, #"{"personal": {"status": true}}"#,
            #"{"personal": {"headers": ["X-CPA-VERSION"]}}"#,
        ] as [String?]
    )
    func anUnreadableFileAnswersNoPool(text: String?) async throws {
        let file = try FixtureFile(text)
        let transport = FixtureTransport(file: file.url, now: { listingNow })
        await #expect(throws: TransportFailure.noConnection) {
            try await transport.send(request(to: .personal))
        }
    }

    @Test("As horas relativas escrevem-se em relação à hora da leitura; as outras ficam como estão")
    func relativeTimesFollowTheHourOfTheRead() async throws {
        let file = try FixtureFile(
            """
            {"personal": {"body": {
              "before": "{{iso-30m}}", "after": "{{iso+2h}}", "seconds": "{{iso-45s}}",
              "reset": "{{epoch+3d}}", "written": "2026-12-01T08:00:00Z", "other": "{{iso}} {{epoch+3w}} {{epoch+99999999999999999999d}}"
            }}}
            """)
        // 16 de dezembro de 2026, 12:00 UTC.
        let transport = FixtureTransport(file: file.url, now: { listingNow })
        let body = try JSONDecoder().decode(
            [String: String].self, from: try await transport.send(request(to: .personal)).body)
        #expect(
            body == [
                "before": "2026-12-16T11:30:00Z", "after": "2026-12-16T14:00:00Z",
                "seconds": "2026-12-16T11:59:15Z",
                // 19 de dezembro de 2026, 12:00 UTC.
                "reset": "1797681600", "written": "2026-12-01T08:00:00Z", "other": "{{iso}} {{epoch+3w}} {{epoch+99999999999999999999d}}",
            ])

        // Uma hora depois, o mesmo ficheiro dá as horas de uma hora depois.
        let later = FixtureTransport(file: file.url, now: { listingNow.addingTimeInterval(3600) })
        let laterBody = try JSONDecoder().decode(
            [String: String].self, from: try await later.send(request(to: .personal)).body)
        #expect(laterBody["before"] == "2026-12-16T12:30:00Z")
        #expect(laterBody["reset"] == "1797685200")
    }
}

@Suite("Os dados fictícios pelo leitor")
struct FixtureReadTests {
    /// O ficheiro `Fixtures/sample-normal.json`, que mostra o estado normal na app.
    private func sampleNormal() throws -> URL {
        try #require(
            Bundle.module.url(forResource: "sample-normal", withExtension: "json", subdirectory: "Fixtures"),
            "Falta a fixture sample-normal.json"
        )
    }

    @Test("O Keychain dos dados fictícios dá uma chave a cada pool, haja ou não ficheiro que se leia")
    func theFixtureKeychainHasAKeyPerPool() throws {
        #expect(Set(FixtureKeychain(file: try sampleNormal()).managementKeys().keys) == Set(Pool.allCases))
        let missing = try FixtureFile()
        #expect(Set(FixtureKeychain(file: missing.url).managementKeys().keys) == Set(Pool.allCases))
    }

    @Test("Um pool que rejeitou a chave volta a ser lido quando o ficheiro muda, e só então")
    func aRejectedPoolIsReadAgainOnceTheFileChanges() async throws {
        let rejected = #"{"personal": {"body": {"files": []}}, "work": {"status": 401}}"#
        let file = try FixtureFile(rejected)
        let reader = ManagementReader(
            transport: FixtureTransport(file: file.url, now: { listingNow }),
            keychain: FixtureKeychain(file: file.url))

        #expect(await reader.refresh(at: listingNow).reads[.work] == .noAccess(.keyRejected))
        // O ficheiro não mudou: a chave rejeitada não se repete, como com um pool verdadeiro.
        #expect(await reader.refresh(at: listingNow).reads[.work] == .noAccess(.keyRejected))

        try file.write(#"{"personal": {"body": {"files": []}}, "work": {"body": {"files": []}}}"#)
        guard case .read = await reader.refresh(at: listingNow).reads[.work] else {
            Issue.record("Work não voltou a ser lido depois de o ficheiro mudar")
            return
        }

        // Voltar a pôr o 401 no ficheiro volta a mostrar a chave rejeitada.
        try file.write(rejected)
        #expect(await reader.refresh(at: listingNow).reads[.work] == .noAccess(.keyRejected))
    }

    @Test(
        "A fixture do estado normal dá, a qualquer hora, os três pools lidos e sem nada a assinalar",
        arguments: [listingNow, listingNow.addingTimeInterval(200 * 86400 + 5 * 3600)]
    )
    func sampleNormalShowsThreeNormalPools(now: Date) async throws {
        let reader = ManagementReader(
            transport: FixtureTransport(file: try sampleNormal(), now: { now }), keychain: FixtureKeychain(file: try sampleNormal()))
        let refresh = await reader.refresh(at: now)

        var pools: [Pool: PoolState] = [:]
        for pool in Pool.allCases {
            guard case .read(let listing) = refresh.reads[pool] else {
                Issue.record("\(pool.name) não foi lido por inteiro")
                return
            }
            pools[pool] = PoolState(status: .read, lastReading: listing, lastReadAt: now)
        }
        let state = RefreshState(
            pools: pools, lastRefreshAt: now, lastAttempt: .succeeded(at: now, incomplete: false),
            sharedAccounts: SharedAccounts.among(pools.values.compactMap(\.lastReading)))
        let shown = state.shownPools(at: now)

        #expect(shown.map(\.pool) == [.personal, .work, .studio])
        #expect(shown.map(\.level) == [.normal, .normal, .normal])
        let totals = shown.map { pool in pool.providers.map { "\($0.provider.name) \($0.total.text)" } }
        #expect(
            totals == [
                ["Claude 106% of 200%", "Codex 37% of 100%"],
                ["Claude 133% of 200%", "Codex 135% of 200%"],
                ["Claude 88% of 100%", "Codex 91% of 100%"],
            ])
    }
}
