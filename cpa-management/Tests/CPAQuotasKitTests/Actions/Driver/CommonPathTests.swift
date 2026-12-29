import Foundation
import Testing

@testable import CPAQuotasKit

// O caminho comum das ações com efeito, com o falso da API de gestão no lugar
// do transporte e uma alteração de `disabled` como caso. Nenhum teste toca na
// rede, no Keychain nem na pasta da app.

private let statusPath = "/v8/management/credentials/status"
private let fieldsPath = "/v8/management/credentials/fields"

/// Retém o resultado antes de chegar à loja, já fora do prazo dos pedidos HTTP.
private struct GatedReader: PoolReader {
    let reader: ManagementReader
    let beforeDelivery: @MainActor @Sendable () async -> Void

    func refresh(at now: Date) async -> Refresh {
        let result = await reader.refresh(at: now)
        await beforeDelivery()
        return result
    }

    func read(_ pool: Pool, at now: Date) async -> PoolReadAttempt {
        await reader.read(pool, at: now)
    }
}

@MainActor
@Suite("O caminho comum: do gesto à verificação")
struct CommonPathTests {
    @Test("Depois do gesto, o condutor lê os três pools antes de mostrar a confirmação")
    func readsTheThreePoolsBeforeTheConfirmation() async throws {
        let bench = DriverBench()
        let account = try await bench.account()

        #expect(bench.driver.start(.disable, on: account))
        guard case .reading(.work) = bench.driver.phase else {
            Issue.record("a janela devia abrir com a leitura do Work")
            return
        }
        _ = await bench.confirmation()

        #expect(bench.api.requests.count == 3)
        #expect(Set(bench.api.requests.map(\.pool)) == Set(Pool.allCases))
        #expect(bench.api.requests.allSatisfy { $0.isListing })
        guard case .slot(.disable, _) = bench.driver.phase else {
            Issue.record("a janela devia mostrar a confirmação")
            return
        }
        // A confirmação conta com o que o pool tem agora.
        #expect(bench.slot.shown[0].listing.accounts.count == 3)
        #expect(bench.slot.shown[0].unreadPools.isEmpty)
    }

    @Test("A leitura do gesto espera pela consulta em curso e não segue a regra dos 10 s")
    func theGestureReadWaitsForARefreshAndIgnoresTheTenSeconds() async throws {
        var release: CheckedContinuation<Void, Never>?
        var deliveries = 0
        let bench = DriverBench { reader in
            GatedReader(reader: reader) {
                deliveries += 1
                if deliveries == 1 { await withCheckedContinuation { release = $0 } }
            }
        }
        let account = try await bench.account()
        #expect(bench.store.refreshNow() == .started)
        await eventually("a consulta do botão leu os três pools") { release != nil }

        #expect(bench.driver.start(.disable, on: account))
        await settle()
        #expect(bench.api.listingReads() == 3)
        #expect(bench.store.refreshNow() == .alreadyRunning)
        release?.resume()
        _ = await bench.confirmation()

        // A da ação corre logo a seguir, dentro dos 10 s em que o botão não lança outra.
        #expect(deliveries == 2)
        #expect(bench.api.listingReads() == 6)
        #expect(bench.store.refreshNow() == .withinInterval(until: bench.clock.now.addingTimeInterval(10)))
    }

    @Test("Imediatamente antes de escrever volta a ler só o pool alvo; depois de escrever, os três")
    func rereadsTheTargetThenWritesThenReadsTheThree() async throws {
        let bench = DriverBench()

        try await bench.runToTheEnd()

        let afterGesture = Array(bench.api.requests.dropFirst(3))
        #expect(afterGesture.count == 5)
        #expect(afterGesture[0].isListing && afterGesture[0].pool == .work)
        #expect(afterGesture[1].method == .patch && afterGesture[1].path == statusPath)
        #expect(afterGesture[2...].allSatisfy { $0.isListing })
        #expect(Set(afterGesture[2...].map(\.pool)) == Set(Pool.allCases))
    }

    @Test("O alvo é o `name` da credencial no seu pool, e a escrita leva só o que muda")
    func theTargetIsTheCredentialName() async throws {
        let bench = DriverBench()

        try await bench.runToTheEnd()

        let write = try #require(bench.api.actionRequests.first)
        #expect(bench.api.actionRequests.count == 1)
        #expect(write.pool == .work)
        #expect(write.fields == ["name": "claude-walter@example.com", "disabled": true])
        #expect(write.headers["Authorization"] == "Bearer fake-key-work")
        #expect(write.headers["Content-Type"] == "application/json")
        #expect(write.timeout == 5)
        #expect(bench.api.credential("walter@example.com", in: .work)?.disabled == true)
    }

    @Test("A ação só se dá por feita quando o alvo mudou e os outros pools não mudaram")
    func doneWhenTheTargetChangedAndTheOthersDidNot() async throws {
        let bench = DriverBench()

        try await bench.runToTheEnd()

        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.kind == .done)
        #expect(outcome.unchangedPools == [.personal, .studio])
        #expect(outcome.changedPools.isEmpty)
        #expect(outcome.unverifiedPools.isEmpty)
        #expect(outcome.lastReading.accounts.first { $0.maskedAddress == "w…@example.com" }?.state == .disabled)
        guard case .result = bench.driver.phase else {
            Issue.record("a janela devia mostrar o resultado")
            return
        }
    }

    @Test("As leituras de uma ação são consultas: o painel fica com o estado novo")
    func theReadsOfAnActionUpdateThePanel() async throws {
        let bench = DriverBench()

        try await bench.runToTheEnd()

        let work = try #require(bench.store.state.pools[.work]?.lastReading)
        #expect(work.accounts.first { $0.maskedAddress == "w…@example.com" }?.state == .disabled)
        #expect(bench.store.state.lastRefreshAt == bench.clock.now)
    }

    @Test("Os passos aparecem pela ordem do percurso, e o último corre enquanto os anteriores já acabaram")
    func theStepsFollowThePath() async throws {
        let bench = DriverBench()
        bench.driver.start(.disable, on: try await bench.account())
        let confirmation = await bench.confirmation()
        // A verificação fica a meio: é aí que se olha para a janela. Antes de
        // escrever só se lê o Work, por isso a leitura do Personal já é a dela.
        bench.api.hold { $0.isListing && $0.pool == .personal }
        confirmation?.confirm()
        var seen: ActionSteps?
        await eventually("os passos chegam à verificação") {
            guard case .steps(let steps) = bench.driver.phase, steps.steps.last?.kind == .verifying else { return false }
            seen = steps
            return true
        }
        #expect(bench.driver.phase?.isRunning == true)
        bench.api.release()
        await bench.end()

        let steps = try #require(seen)
        #expect(steps.title == "Probe title")
        #expect(steps.steps.map(\.kind) == [.targetUnchanged(.work), .writing("Probing…"), .verifying])
        #expect(steps.steps.map(\.isDone) == [true, true, false])
    }

    @Test("Outro pool que não foi lido não trava a ação, e fica fora da comparação")
    func anUnreadOtherPoolDoesNotBlock() async throws {
        let bench = DriverBench()
        let account = try await bench.account()
        bench.api.setUnreachable(.studio)

        bench.driver.start(.disable, on: account)
        await bench.confirmation()?.confirm()
        await bench.end()

        // A confirmação sabe que pool ficou por ler.
        #expect(bench.slot.shown[0].unreadPools == [.studio])
        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.kind == .done)
        #expect(outcome.unchangedPools == [.personal])
        #expect(outcome.unverifiedPools == [.studio])
    }

    @Test("Outro pool lido antes e por ler depois não trava a confirmação, e o resultado sabe-o")
    func anOtherPoolUnreadAfterwardsDoesNotBlock() async throws {
        let bench = DriverBench()
        bench.api.before({ $0.method == .patch }) { $0.setUnreachable(.personal) }

        try await bench.runToTheEnd()

        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.kind == .done)
        #expect(outcome.unchangedPools == [.studio])
        #expect(outcome.unverifiedPools == [.personal])
        // Nada se repõe por causa de um pool que não respondeu.
        #expect(bench.api.actionRequests.count == 1)
    }

    @Test("Só corre uma ação de cada vez")
    func oneActionAtATime() async throws {
        let bench = DriverBench()
        let walter = try await bench.account()
        let dora = try await bench.account("dora@example.org")

        #expect(bench.driver.start(.disable, on: walter))
        // Durante a leitura, na confirmação e nos passos: nenhuma outra começa.
        #expect(!bench.driver.start(.disable, on: dora))
        let confirmation = await bench.confirmation()
        #expect(!bench.driver.start(.disable, on: dora))
        confirmation?.confirm()
        #expect(!bench.driver.start(.disable, on: dora))
        await bench.end()
        // Com o resultado à vista ainda é a mesma janela.
        #expect(!bench.driver.start(.disable, on: dora))

        #expect(bench.slot.runs.count == 1)
        #expect(bench.api.actionRequests.count == 1)
        #expect(bench.api.credential("dora@example.org", in: .work)?.disabled == false)

        // Fechada a janela, a ação seguinte pode começar.
        bench.driver.close()
        #expect(bench.driver.phase == nil)
        #expect(bench.driver.start(.disable, on: dora))
    }

    @Test("Uma ação só começa por um gesto: sem ele, o condutor não lê nem escreve")
    func nothingHappensWithoutAGesture() async throws {
        let bench = DriverBench()
        _ = try await bench.account()

        await settle()

        #expect(bench.api.requests.isEmpty)
        #expect(bench.driver.phase == nil)
        #expect(bench.log.events.isEmpty)
    }

    @Test("Cada confirmação vale para uma só alteração: a ação seguinte volta a pedi-la")
    func eachConfirmationHoldsForOneChange() async throws {
        let bench = DriverBench()
        try await bench.runToTheEnd()
        bench.driver.close()

        bench.driver.start(.disable, on: try await bench.account("dora@example.org"))
        _ = await bench.confirmation(2)
        await settle()

        // A segunda ação ficou à espera do seu gesto: nada mais foi escrito.
        #expect(bench.api.actionRequests.count == 1)
        guard case .slot = bench.driver.phase else {
            Issue.record("a segunda ação devia esperar pela sua confirmação")
            return
        }
    }

    @Test("A janela só fecha por um gesto, e nunca enquanto a ação corre")
    func theWindowClosesOnlyByAGesture() async throws {
        let bench = DriverBench()
        let opened = Counter()
        let closed = Counter()
        bench.driver.onStart = { opened.count += 1 }
        bench.driver.onClose = { closed.count += 1 }

        bench.driver.start(.disable, on: try await bench.account())
        // A meio da leitura, fechar não faz nada.
        bench.driver.close()
        #expect(bench.driver.phase?.isRunning == true)
        await bench.confirmation()?.confirm()
        bench.driver.close()
        await bench.end()

        // A ação correu até ao fim, e o resultado fica até ao gesto.
        #expect(bench.slot.outcomes.first?.kind == .done)
        await settle()
        #expect(bench.driver.phase != nil)
        #expect(closed.count == 0)

        bench.driver.close()
        #expect(bench.driver.phase == nil)
        #expect(opened.count == 1)
        #expect(closed.count == 1)
    }

    @Test("Cancelar na confirmação fecha a janela sem escrever nada")
    func cancellingAtTheConfirmationWritesNothing() async throws {
        let bench = DriverBench()

        bench.driver.start(.disable, on: try await bench.account())
        _ = await bench.confirmation()
        bench.driver.close()
        await eventually("a janela fecha") { bench.driver.phase == nil }

        #expect(bench.api.actionRequests.isEmpty)
        #expect(bench.log.events.isEmpty)
    }

    @Test("«Try Again» recomeça do princípio, pela leitura dos três pools")
    func tryAgainStartsOver() async throws {
        let bench = DriverBench()
        bench.slot.offersTryAgain = true
        try await bench.runToTheEnd()
        let readsBefore = bench.api.listingReads()

        bench.driver.tryAgain()
        _ = await bench.confirmation(2)

        #expect(bench.api.listingReads() == readsBefore + 3)
        #expect(bench.slot.runs.count == 2)
    }

    @Test("Sem «Try Again» no resultado, o gesto não faz nada")
    func tryAgainOnlyWhenOffered() async throws {
        let bench = DriverBench()
        try await bench.runToTheEnd()

        bench.driver.tryAgain()
        await settle()

        #expect(bench.slot.runs.count == 1)
    }

    @Test("Um comando sem lugar que o conduza não começa nada")
    func aCommandWithoutASlotDoesNotStart() async throws {
        let bench = DriverBench()
        // Nenhum lugar conduz comando algum.
        let driver = ActionDriver(
            store: bench.store,
            seams: ActionSeams(reader: bench.reader, clock: bench.clock, changeLog: bench.log, listener: nil),
            slots: ActionSlots([]))
        let account = try await bench.account()

        #expect(driver.commands.isEmpty)
        for command in [AccountCommand.disable, .enable, .changePriorities, .reauthenticate] {
            #expect(!driver.start(command, on: account))
        }
        await settle()
        #expect(bench.api.requests.isEmpty)
        #expect(driver.phase == nil)
    }

    @Test("O lugar de uma ação recebe as costuras do condutor, a escuta em localhost incluída")
    func theSlotGetsTheSeams() async throws {
        let bench = DriverBench()

        bench.driver.start(.reauthenticate, on: try await bench.account())
        _ = await bench.confirmation()

        let run = try #require(bench.slot.runs.first)
        #expect(run.clock.now == bench.clock.now)
        #expect(try run.changeLog.entries().isEmpty)
        let listener = try #require(run.listener)
        _ = try await listener.listen(on: 1455)
        #expect(bench.listener.listenedPorts == [1455])
    }

    @Test("Um pedido que é só de uma ação vai sempre para o pool alvo, pelas rotas das ações")
    func aSlotsOwnRequestGoesToTheTarget() async throws {
        let bench = DriverBench()
        bench.driver.start(.reauthenticate, on: try await bench.account("carla@example.com"))
        _ = await bench.confirmation()
        let run = try #require(bench.slot.runs.first)

        // O `name` desta conta existe também no Personal: o pedido não lhe chega.
        let answer = await run.send(
            .oauthAuthURL,
            query: [URLQueryItem(name: "provider", value: "codex"), URLQueryItem(name: "name", value: "codex-carla@example.com")])

        guard case .answered(let response) = answer else {
            Issue.record("o pool alvo devia responder")
            return
        }
        #expect(response.status == 200)
        #expect(bench.api.actionRequests.map(\.pool) == [.work])
        #expect(bench.api.actionRequests.first?.path == "/v8/management/oauth/auth-url")
        #expect(bench.api.actionRequests.first?.headers["Authorization"] == "Bearer fake-key-work")
    }

    @Test(
        "Um lugar não escreve `disabled` nem `priority` por fora do caminho comum: o pedido não sai",
        arguments: [ActionRoute.credentialStatus, .credentialFields])
    func aSlotCannotWriteOutsideTheCommonPath(route: ActionRoute) async throws {
        let bench = DriverBench()
        bench.driver.start(.disable, on: try await bench.account())
        _ = await bench.confirmation()
        let run = try #require(bench.slot.runs.first)

        let answer = await run.send(route, fields: ["name": "claude-walter@example.com", "disabled": true, "priority": 9])

        guard case .notSent = answer else {
            Issue.record("uma escrita por fora do caminho comum não é enviada")
            return
        }
        #expect(bench.api.actionRequests.isEmpty)
        #expect(bench.log.events.isEmpty)
    }

    @Test("Uma ação que não escreve verifica pelos três pools que nada mudou")
    func verifyComparesTheThreePools() async throws {
        let bench = DriverBench()
        bench.driver.start(.reauthenticate, on: try await bench.account())
        _ = await bench.confirmation()
        let run = try #require(bench.slot.runs.first)

        let unchanged = await run.verify()
        bench.api.change("ana@example.com", in: .personal) { $0.priority = 7 }
        let changed = await run.verify()

        #expect(unchanged.isConfirmed)
        #expect(unchanged.unchangedPools == [.personal, .studio])
        #expect(changed.changedPools == [.personal])
        #expect(!changed.isConfirmed)
    }
}

@MainActor
private final class Counter {
    var count = 0
}
