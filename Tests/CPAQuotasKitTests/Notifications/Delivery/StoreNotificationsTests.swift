import Foundation
import Testing

@testable import CPAQuotasKit

// Os avisos ligados à loja de estado, como o ponto de entrada os liga: a loja
// diz que uma consulta acabou, e o despacho trata dela. Com o leitor, o relógio
// e a entrega falsos.

/// Uma conta Codex fictícia com o token expirado.
private let expiredJSON = accountJSON(
    name: "codex-rui@example.org", provider: "codex", email: "rui@example.org",
    replacing: ["access_token_expires_at": "\"2026-12-16T09:00:00Z\""])
private let renewedJSON = accountJSON(name: "codex-rui@example.org", provider: "codex", email: "rui@example.org")

private func refresh(work: String) -> Refresh {
    refreshOf([
        .personal: poolRead(.personal, accountJSON(name: "claude-ana@example.com", email: "ana@example.com")),
        .work: poolRead(.work, work),
        .studio: poolRead(.studio, accountJSON(name: "claude-eva@example.com", email: "eva@example.com")),
    ])
}

@MainActor
@Suite("O que a loja diz de cada consulta que acaba")
struct StoreRefreshFinishedTests {
    let clock = FakeClock()

    private func store(_ refresh: Refresh) -> (StateStore, FakeReader, () -> [FinishedRefresh]) {
        let reader = FakeReader(refresh)
        let store = StateStore(reader: reader, clock: clock)
        var finished: [FinishedRefresh] = []
        store.onRefreshFinished = { finished.append($0) }
        return (store, reader, { finished })
    }

    @Test("Cada consulta que acaba é dita uma vez, com o que veio e a hora, seja de quem for o pedido")
    func everyRefresh() async {
        let (store, reader, finished) = store(threePoolsRead())

        await store.refreshForAction()
        clock.advance(by: 120)
        #expect(store.refreshNow() == .started)
        await eventually("a consulta do botão acabar") { finished().count == 2 }
        clock.advance(by: 120)
        reader.answer(with: refreshOf([:], failure: .timedOut))
        await store.refreshForAction()

        #expect(finished().map(\.at) == [0, 120, 240].map { listingNow.addingTimeInterval($0) })
        #expect(finished().map(\.refresh) == [threePoolsRead(), threePoolsRead(), refreshOf([:], failure: .timedOut)])
        #expect(finished().allSatisfy { $0.unreachableSince.isEmpty })
    }

    @Test("A leitura só do pool alvo de uma ação não é uma consulta: não se diz")
    func targetPoolRead() async {
        let (store, _, finished) = store(threePoolsRead())

        _ = await store.readForAction(.work)

        #expect(finished().isEmpty)
    }

    @Test("A loja guarda a hora da primeira consulta a que um pool deixou de responder, até ele responder")
    func unreachableSince() async {
        let (store, reader, finished) = store(threePoolsRead())
        await store.refreshForAction()
        let withoutWork = refreshOf([
            .personal: poolRead(.personal, accountJSON(name: "claude-ana@example.com", email: "ana@example.com")),
            .studio: .noAccess(.keyRejected),
        ])
        let since = listingNow.addingTimeInterval(120)

        reader.answer(with: withoutWork)
        clock.advance(by: 120)
        await store.refreshForAction()
        #expect(finished().last?.unreachableSince == [.work: since])

        // Continua sem responder, e uma consulta falhada não muda nada.
        clock.advance(by: 120)
        await store.refreshForAction()
        reader.answer(with: refreshOf([:], failure: .timedOut))
        clock.advance(by: 120)
        await store.refreshForAction()
        #expect(finished().last?.unreachableSince == [.work: since])

        reader.answer(with: threePoolsRead())
        clock.advance(by: 120)
        await store.refreshForAction()
        #expect(finished().last?.unreachableSince == [:])

        // Volta a deixar de responder: a hora é a nova.
        reader.answer(with: withoutWork)
        clock.advance(by: 120)
        await store.refreshForAction()
        #expect(finished().last?.unreachableSince == [.work: listingNow.addingTimeInterval(600)])
    }

    @Test("Um pool que responde à leitura de uma ação já não está sem responder")
    func targetPoolAnswers() async {
        let withoutWork = refreshOf([
            .personal: poolRead(.personal, accountJSON(name: "claude-ana@example.com", email: "ana@example.com"))
        ])
        let (store, reader, finished) = store(withoutWork)
        await store.refreshForAction()
        #expect(finished().last?.unreachableSince.keys.sorted { $0.name < $1.name } == [.studio, .work])

        reader.answer(with: threePoolsRead())
        _ = await store.readForAction(.work)
        reader.answer(with: withoutWork)
        clock.advance(by: 120)
        await store.refreshForAction()

        #expect(finished().last?.unreachableSince == [.studio: listingNow, .work: listingNow.addingTimeInterval(120)])
    }
}

@MainActor
@Suite("Os avisos a cada consulta da loja")
struct StoreNotificationsTests {
    let clock = FakeClock(now: panelNow.addingTimeInterval(-6 * minute))
    let delivery = FakeNotificationDelivery()

    /// A loja e o despacho, ligados como no ponto de entrada.
    private func app(
        _ refresh: Refresh, folder: URL, delivery: FakeNotificationDelivery? = nil
    ) -> (StateStore, FakeReader, NotificationDispatcher) {
        let delivery = delivery ?? self.delivery
        let reader = FakeReader(refresh)
        let store = StateStore(reader: reader, clock: clock)
        let dispatcher = NotificationDispatcher(
            delivery: delivery, memoryFile: SituationMemoryFile(folder: folder), marking: .real,
            region: { panelRegion })
        dispatcher.follow(store)
        return (store, reader, dispatcher)
    }

    @Test("A cada consulta a app corre as regras e entrega e retira o que elas devolvem")
    func deliversAndWithdraws() async throws {
        try await withFakeAppFolder { folder in
            let (store, reader, _) = app(refresh(work: renewedJSON), folder: folder)
            await store.refreshForAction()

            reader.answer(with: refresh(work: expiredJSON))
            for _ in 0..<2 {
                clock.advance(by: 120)
                await store.refreshForAction()
            }
            await eventually("o aviso ser entregue") { delivery.delivered.count == 1 }
            #expect(delivery.delivered.map(\.title) == ["Token expired"])
            #expect(delivery.delivered.map(\.body) == ["Codex · r…@example.org in Work"])

            reader.answer(with: refresh(work: renewedJSON))
            clock.advance(by: 120)
            await store.refreshForAction()
            await eventually("o aviso ser retirado") { delivery.delivered.isEmpty }
        }
    }

    @Test("As consultas tratam-se pela ordem em que acabam, depois do arranque, que pede a autorização")
    func inOrder() async throws {
        try await withFakeAppFolder { folder in
            let delivery = FakeNotificationDelivery(authorization: .notDetermined)
            let (store, reader, dispatcher) = app(refresh(work: renewedJSON), folder: folder, delivery: delivery)
            dispatcher.launch()
            await store.refreshForAction()
            reader.answer(with: refresh(work: expiredJSON))
            for _ in 0..<2 {
                clock.advance(by: 120)
                await store.refreshForAction()
            }
            reader.answer(with: refresh(work: renewedJSON))
            clock.advance(by: 120)
            await store.refreshForAction()

            await eventually("o aviso ser entregue e retirado") {
                delivery.calls.contains { if case .withdraw = $0 { true } else { false } }
            }
            let identifier = try #require(
                delivery.calls.compactMap { if case .deliver(let identifier) = $0 { identifier } else { nil } }.first)
            #expect(
                delivery.calls.filter { $0 != .authorization } == [
                    .requestAuthorization, .deliver(identifier), .withdraw([identifier]),
                ])
            #expect(delivery.calls.first == .authorization)
            #expect(delivery.delivered == [])
        }
    }

    @Test("Com o pedido de autorização por responder, as consultas tratam-se na mesma, e a memória avança")
    func unansweredRequest() async throws {
        try await withFakeAppFolder { folder in
            let delivery = FakeNotificationDelivery(authorization: .notDetermined)
            delivery.holdRequest()
            let (store, reader, dispatcher) = app(refresh(work: renewedJSON), folder: folder, delivery: delivery)
            dispatcher.launch()
            await store.refreshForAction()
            reader.answer(with: refresh(work: expiredJSON))
            for _ in 0..<2 {
                clock.advance(by: 120)
                await store.refreshForAction()
            }

            // O macOS recusa o aviso enquanto a autorização não estiver dada.
            await eventually("a app tentar entregar o aviso") {
                delivery.calls.contains { if case .deliver = $0 { true } else { false } }
            }
            #expect(delivery.delivered == [])
            #expect(delivery.requestCount == 1)
            #expect(SituationMemoryFile(folder: folder).load()?.entries.values.map(\.mark) == [.notified])

            // Responder depois não traz o aviso antigo.
            delivery.answerRequest()
            await eventually("a app saber da autorização") { dispatcher.authorization == .authorized }
            clock.advance(by: 120)
            await store.refreshForAction()
            await settle()
            #expect(delivery.delivered == [])
            #expect(delivery.requestCount == 1)
        }
    }

    @Test("O aviso do pool que deixou de responder diz a hora da primeira consulta sem resposta")
    func unreachablePool() async throws {
        try await withFakeAppFolder { folder in
            let (store, reader, _) = app(threePoolsRead(), folder: folder)
            await store.refreshForAction()
            reader.answer(
                with: refreshOf([
                    .personal: poolRead(.personal, accountJSON(name: "claude-ana@example.com", email: "ana@example.com"))
                ]))
            // A primeira consulta sem resposta é às 17:56, e o aviso sai às 17:58.
            clock.advance(by: 240)
            await store.refreshForAction()
            clock.advance(by: 120)
            await store.refreshForAction()

            await eventually("os dois avisos serem entregues") { delivery.delivered.count == 2 }
            #expect(delivery.delivered.map(\.title) == ["Work unreachable", "Studio unreachable"])
            #expect(delivery.delivered.map(\.body) == ["No response since 17:56", "No response since 17:56"])
        }
    }
}
