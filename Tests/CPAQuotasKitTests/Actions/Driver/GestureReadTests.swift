import Foundation
import Testing

@testable import CPAQuotasKit

// O que a leitura do gesto pode mostrar antes de haver confirmação, e os
// pedidos que a app sabe fazer.

@MainActor
@Suite("O condutor: a leitura do gesto e os pedidos")
struct GestureReadTests {
    /// Os pedidos das ações sobre um transporte falso, com as chaves fictícias.
    private func requests(
        on transport: any ManagementTransport, keychain: FakeKeychain = FakeKeychain()
    ) -> ActionRequests {
        ActionRequests(reader: ManagementReader(transport: transport, keychain: keychain), clock: FakeClock())
    }

    @Test("Se o pool alvo não responde à leitura do gesto, a ação para e nada se escreve")
    func theTargetDoesNotAnswer() async throws {
        let bench = DriverBench()
        let account = try await bench.account()
        bench.api.setUnreachable(.work)

        bench.driver.start(.disable, on: account)
        await bench.end()

        #expect(bench.stop == .targetUnreachable(.work))
        #expect(bench.slot.runs.isEmpty)
        #expect(bench.api.actionRequests.isEmpty)
    }

    @Test("Se nenhum pool responde, a ação para como com o pool alvo sem responder")
    func noPoolAnswers() async throws {
        let bench = DriverBench()
        let account = try await bench.account()
        for pool in Pool.allCases { bench.api.setUnreachable(pool) }

        bench.driver.start(.disable, on: account)
        await bench.end()

        #expect(bench.stop == .targetUnreachable(.work))
    }

    @Test("Sem chave para o pool alvo, a ação para sem acesso e nenhum pedido lhe é enviado")
    func noKeyForTheTarget() async throws {
        let bench = DriverBench()
        let account = try await bench.account()
        bench.keychain.store(nil, for: .work)

        bench.driver.start(.disable, on: account)
        await bench.end()

        #expect(bench.stop == .targetNoAccess(.work, .noKey))
        #expect(bench.api.requests.allSatisfy { $0.pool != .work })
    }

    @Test("Depois de o pool rejeitar a chave, a ação para e a app não repete o pedido")
    func theTargetRejectsTheKey() async throws {
        let bench = DriverBench()
        let account = try await bench.account()
        bench.keychain.store("wrong-fake-key", for: .work)

        bench.driver.start(.disable, on: account)
        await bench.end()
        #expect(bench.stop == .targetNoAccess(.work, .keyRejected))
        bench.driver.close()
        // Um segundo gesto não volta a enviar a chave rejeitada.
        bench.driver.start(.disable, on: account)
        await bench.end()

        #expect(bench.stop == .targetNoAccess(.work, .keyRejected))
        #expect(bench.api.requests.count { $0.pool == .work } == 1)
    }

    @Test("Se a conta já não está no pool, a ação para: o alvo é o `name` nesse pool")
    func theAccountIsGone() async throws {
        let bench = DriverBench()
        let account = try await bench.account()
        bench.api.remove("walter@example.com", from: .work)

        bench.driver.start(.disable, on: account)
        await bench.end()

        #expect(bench.stop == .accountNotFound(account))
        #expect(bench.slot.runs.isEmpty)
    }

    @Test("Se o `name` aparece repetido no pool, a ação para: não se sabe em que credencial se escreve")
    func theNameIsDuplicated() async throws {
        let bench = DriverBench()
        let account = try await bench.account()
        bench.api.add(FakeCredential("walter@example.com"), to: .work)

        bench.driver.start(.disable, on: account)
        await bench.end()

        #expect(bench.stop == .unavailable(.account(.duplicateAccount), in: .work))
        #expect(bench.slot.runs.isEmpty)
    }

    @Test("Um pool alvo de versão desconhecida fica com a ação indisponível")
    func theTargetHasAnUnknownVersion() async throws {
        let bench = DriverBench()
        let account = try await bench.account()
        bench.api.setVersion(nil, of: .work)

        bench.driver.start(.disable, on: account)
        await bench.end()

        #expect(bench.stop == .unavailable(.pool(.unknownVersion), in: .work))
    }

    @Test("Se a conta já não pode receber o comando, é o lugar da ação que o diz")
    func theCommandNoLongerApplies() async throws {
        let bench = DriverBench()
        let account = try await bench.account()
        // Entre o painel e o gesto, a conta foi desativada por fora.
        bench.api.change("walter@example.com", in: .work) { $0.disabled = true }

        bench.driver.start(.disable, on: account)
        _ = await bench.confirmation()

        #expect(bench.slot.shown.first?.isStillOffered == false)
        #expect(bench.slot.shown.first?.account.state == .disabled)
    }

    @Test("O estado que conta é o que o pool diz agora, não o que o painel mostrava")
    func theFreshStateCounts() async throws {
        let bench = DriverBench()
        let account = try await bench.account()
        bench.api.change("walter@example.com", in: .work) { $0.priority = 8 }

        bench.driver.start(.disable, on: account)
        _ = await bench.confirmation()

        #expect(bench.slot.shown.first?.account.priority == 8)
        #expect(bench.slot.shown.first?.isStillOffered == true)
    }

    @Test("Se, antes de escrever, o pool alvo ficou com uma conta ilegível, a ação para sem escrever")
    func theTargetBecameIncompleteBeforeTheWrite() async throws {
        let bench = DriverBench()
        bench.driver.start(.disable, on: try await bench.account())
        let confirmation = await bench.confirmation()
        bench.api.change("dora@example.org", in: .work) { $0.email = "" ; $0.name = "claude-dora@example.org" }

        confirmation?.confirm()
        await bench.end()

        #expect(bench.stop == .unavailable(.pool(.incomplete), in: .work))
        #expect(bench.api.actionRequests.isEmpty)
        #expect(bench.log.events.isEmpty)
    }

    // MARK: - Os pedidos

    @Test("A app usa só os pedidos da leitura e das três ações, sob /v8/management")
    func onlyTheManagementRoutes() async throws {
        #expect(
            Set(ActionRoute.allCases.map { "\($0.method.rawValue) \($0.path)" }) == [
                "PATCH /v8/management/credentials/status",
                "PATCH /v8/management/credentials/fields",
                "GET /v8/management/oauth/auth-url",
                "POST /v8/management/oauth/callback",
                "GET /v8/management/oauth/status",
                "DELETE /v8/management/oauth/session",
            ])

        // Uma ação inteira, com reposição: nenhum pedido sai desses caminhos.
        let bench = DriverBench()
        bench.api.before({ $0.method == .patch }) { api in
            api.change("ana@example.com", in: .personal) { $0.disabled = true }
        }
        try await bench.runToTheEnd()

        let allowed = Set(ActionRoute.allCases.map(\.path)).union(["/v8/management/credentials"])
        #expect(bench.api.requests.allSatisfy { allowed.contains($0.path) })
        #expect(bench.api.requests.allSatisfy { $0.path.hasPrefix("/v8/management/") })
        #expect(bench.api.requests.allSatisfy { $0.timeout == 5 })
    }

    @Test("Sem chave de gestão para o pool, um pedido de uma ação não é enviado")
    func anActionRequestNeedsAKey() async {
        let api = ManagementAPIFake(DriverBench.pools)
        let requests = requests(on: api, keychain: FakeKeychain([.personal: "fake-key-personal"]))

        let answer = await requests.send(.credentialStatus, to: .work, fields: ["name": "x", "disabled": true])

        guard case .noAccess(.noKey) = answer else {
            Issue.record("sem chave não há pedido")
            return
        }
        #expect(api.requests.isEmpty)
    }

    @Test("Um pedido de uma ação a um pool que não responde fica sem resposta")
    func anActionRequestWithoutAnAnswer() async {
        let api = ManagementAPIFake(DriverBench.pools)
        api.setUnreachable(.work)
        let requests = requests(on: api)

        let answer = await requests.send(.oauthStatus, to: .work, query: [URLQueryItem(name: "state", value: "s")])

        guard case .noAnswer = answer else {
            Issue.record("um pool que não responde deixa o pedido sem resposta")
            return
        }
    }

    @Test("O condutor corta ele próprio um pedido de escrita que nunca tem resposta, aos 5 s", .timeLimit(.minutes(1)))
    func aWriteThatNeverAnswersIsCutAtFiveSeconds() async {
        let transport = FakeTransport([.work: .never])
        let requests = requests(on: transport)

        let clock = ContinuousClock()
        let started = clock.now
        let answer = await requests.send(.credentialStatus, to: .work, fields: ["name": "x", "disabled": true])
        let elapsed = clock.now - started

        guard case .noAnswer = answer else {
            Issue.record("um pedido cortado fica sem resposta")
            return
        }
        #expect(elapsed >= .seconds(4.9) && elapsed < .seconds(10))
        #expect(transport.requests.count == 1)
    }

    @Test("Um corpo que não se consegue escrever em JSON não é enviado")
    func aBodyThatIsNotJSONIsNotSent() async {
        let api = ManagementAPIFake(DriverBench.pools)
        let requests = requests(on: api)

        let answer = await requests.send(.credentialFields, to: .work, fields: ["name": "x", "priority": Date.now])

        guard case .notSent = answer else {
            Issue.record("um corpo que não é JSON não sai")
            return
        }
        #expect(api.requests.isEmpty)
    }

    // MARK: - O falso da API de gestão

    @Test("O falso da API de gestão responde a todas as rotas das três ações")
    func theFakeAnswersEveryRoute() async throws {
        let api = ManagementAPIFake(DriverBench.pools)
        let requests = requests(on: api)
        // Os campos de texto da resposta.
        func fields(_ answer: ActionAnswer) throws -> (status: Int, body: [String: String]) {
            guard case .answered(let response) = answer else { throw FakeRouteFailure.noAnswer }
            let body = try JSONSerialization.jsonObject(with: response.body) as? [String: Any] ?? [:]
            return (response.status, body.compactMapValues { $0 as? String })
        }
        let name = "codex-carla@example.com"

        // As duas escritas.
        let status = try fields(
            await requests.send(.credentialStatus, to: .work, fields: ["name": name, "disabled": true]))
        let priority = try fields(
            await requests.send(.credentialFields, to: .work, fields: ["name": name, "priority": 4]))
        #expect(status.status == 200 && priority.status == 200)
        #expect(api.credential("carla@example.com", in: .work)?.disabled == true)
        #expect(api.credential("carla@example.com", in: .work)?.priority == 4)
        // O mesmo `name` noutro pool é outra credencial: não mudou.
        #expect(api.credential("carla@example.com", in: .personal)?.disabled == false)

        // O início de sessão apontado à conta, até ao fim.
        let target = [URLQueryItem(name: "provider", value: "codex"), URLQueryItem(name: "name", value: name)]
        let started = try fields(await requests.send(.oauthAuthURL, to: .work, query: target))
        let session = try #require(started.body["state"])
        #expect(started.body["target_auth_id"] == "id-\(name)")
        #expect(started.body["url"]?.contains(session) == true)
        let state = [URLQueryItem(name: "state", value: session)]
        #expect(try fields(await requests.send(.oauthStatus, to: .work, query: state)).body["status"] == "wait")
        let callback = try fields(
            await requests.send(
                .oauthCallback, to: .work,
                fields: ["provider": "codex", "redirect_url": "http://localhost:1455/auth/callback?code=c&state=\(session)"]))
        #expect(callback.status == 200)
        #expect(try fields(await requests.send(.oauthStatus, to: .work, query: state)).body["status"] == "ok")

        // A recusa de identidade e o abandono.
        api.setSignIn(.anotherAccount)
        let second = try fields(await requests.send(.oauthAuthURL, to: .work, query: target))
        let secondSession = try #require(second.body["state"])
        let refused = [URLQueryItem(name: "state", value: secondSession)]
        _ = await requests.send(
            .oauthCallback, to: .work, fields: ["state": secondSession, "code": "c"])
        let refusal = try fields(await requests.send(.oauthStatus, to: .work, query: refused))
        #expect(refusal.body["status"] == "error")
        #expect(refusal.body["error"] == "Authenticated account does not match target credential")
        #expect(try fields(await requests.send(.oauthSession, to: .work, query: refused)).status == 200)
        #expect(api.cancelledSessions == [secondSession])
        #expect(try fields(await requests.send(.oauthStatus, to: .work, query: refused)).status == 404)

        // Um pool que não aponta o início de sessão não devolve o alvo.
        api.setConfirmsTarget(false)
        let untargeted = try fields(await requests.send(.oauthAuthURL, to: .work, query: target))
        #expect(untargeted.status == 200)
        #expect(untargeted.body["target_auth_id"] == nil)

        // Cada rota foi pedida com o seu método.
        #expect(Set(api.actionRequests.map(\.path)) == Set(ActionRoute.allCases.map(\.path)))
        for request in api.actionRequests {
            #expect(ActionRoute.allCases.first { $0.path == request.path }?.method == request.method)
        }
    }

    @Test("O falso recusa uma chave que não é a do pool, e responde 404 fora das rotas")
    func theFakeChecksTheKeyAndTheRoute() async throws {
        let api = ManagementAPIFake(DriverBench.pools)
        func send(_ method: ManagementRequest.Method, _ path: String, key: String) async throws -> Int {
            try await api.send(
                ManagementRequest(
                    pool: .work, method: method, path: path, headers: ["Authorization": "Bearer \(key)"], timeout: 5)
            ).status
        }

        #expect(try await send(.get, "/v8/management/credentials", key: "fake-key-personal") == 401)
        #expect(try await send(.get, "/v8/management/credentials", key: "fake-key-work") == 200)
        #expect(try await send(.delete, "/v8/management/credentials", key: "fake-key-work") == 404)
        #expect(try await send(.get, "/v0/management/credentials", key: "fake-key-work") == 404)
    }
}

private enum FakeRouteFailure: Error {
    case noAnswer
}
