import Foundation
import Testing

@testable import CPAQuotasKit

@MainActor
@Suite("Quando a loja consulta", .timeLimit(.minutes(1)))
struct StoreCadenceTests {
    let clock = FakeClock()
    let reader = FakeReader(threePoolsRead())
    let store: StateStore

    init() {
        store = StateStore(reader: reader, clock: clock)
    }

    /// Espera pela consulta número `count` e pela espera seguinte da cadência.
    private func cadenceRefresh(_ count: Int) async {
        await eventually("a consulta \(count) da cadência") {
            reader.refreshCount == count && clock.sleeperCount == 1
        }
    }

    @Test("Os 2 minutos e os 10 s são constantes no código")
    func constants() {
        #expect(StateStore.refreshInterval == 120)
        #expect(StateStore.requestInterval == 10)
    }

    // MARK: A cadência

    @Test("A loja consulta ao arrancar a cadência e depois de 2 em 2 minutos")
    func refreshesEveryTwoMinutes() async {
        store.start()
        await cadenceRefresh(1)
        #expect(store.state.lastRefreshAt == listingNow)

        clock.advance(by: 119)
        await settle()
        #expect(reader.refreshCount == 1)

        clock.advance(by: 1)
        await cadenceRefresh(2)
        #expect(store.state.lastRefreshAt == listingNow.addingTimeInterval(120))

        clock.advance(by: 120)
        await cadenceRefresh(3)
    }

    @Test("Cada disparo da cadência diz quanto se atrasou em relação aos 2 minutos")
    func eachCadenceFireTellsItsDelay() async {
        var delays: [TimeInterval] = []
        store.onCadenceFire = { delays.append($0) }
        store.start()
        await cadenceRefresh(1)
        #expect(delays.isEmpty)

        clock.advance(by: 120)
        await cadenceRefresh(2)
        // O macOS só acordou a app 7,5 s depois da hora.
        clock.advance(by: 127.5)
        await cadenceRefresh(3)

        #expect(delays == [0, 7.5])
    }

    @Test("A cadência para quando o Mac suspende e retoma, com uma consulta, quando acorda")
    func cadenceStopsWhileTheMacSleeps() async {
        store.start()
        await cadenceRefresh(1)

        store.macWillSleep()
        await eventually("a cadência parar") { clock.sleeperCount == 0 }
        clock.advance(by: 3600)
        await settle()
        #expect(reader.refreshCount == 1)

        store.macDidWake()
        await cadenceRefresh(2)
        #expect(store.state.lastRefreshAt == listingNow.addingTimeInterval(3600))

        clock.advance(by: 120)
        await cadenceRefresh(3)
    }

    @Test("Uma consulta falhada não tem nova tentativa rápida: a seguinte vem aos 2 minutos")
    func noQuickRetryAfterAFailure() async {
        reader.answer(with: refreshOf([:], failure: .noConnection))
        store.start()
        await cadenceRefresh(1)
        #expect(store.state.lastAttempt == .failed(.noConnection, at: listingNow))

        clock.advance(by: 119)
        await settle()
        #expect(reader.refreshCount == 1)

        clock.advance(by: 1)
        await cadenceRefresh(2)
    }

    @Test("A cadência espera por uma leitura do pool alvo em curso e consulta a seguir")
    func cadenceRefreshesAfterATargetPoolRead() async {
        reader.hold()
        let action = Task { await store.readForAction(.work) }
        await eventually("a leitura do pool alvo em curso") { reader.calls.count == 1 }

        store.start()
        await settle()
        #expect(reader.calls == [.read(.work, at: listingNow)])

        reader.release()
        _ = await action.value
        await cadenceRefresh(1)
        #expect(reader.calls == [.read(.work, at: listingNow), .refresh(at: listingNow)])
    }

    @Test("A cadência junta-se à consulta de uma ação que acabou de começar")
    func cadenceJoinsAnActionRefresh() async {
        // A cadência arranca logo a seguir à ação, antes de o leitor ser chamado.
        let action = Task { await store.refreshForAction() }
        store.start()

        _ = await action.value
        await eventually("a espera da cadência") { clock.sleeperCount == 1 }
        await settle()
        #expect(reader.refreshCount == 1)
    }

    @Test("Uma consulta em curso quando o Mac suspende acaba, e a cadência não retoma")
    func refreshInFlightWhenTheMacSleeps() async {
        reader.hold()
        store.start()
        await eventually("a consulta em curso") { reader.refreshCount == 1 }

        store.macWillSleep()
        reader.release()
        await eventually("a consulta acabar") { store.state.lastRefreshAt == listingNow }
        await settle()
        #expect(clock.sleeperCount == 0)
        clock.advance(by: 600)
        await settle()
        #expect(reader.refreshCount == 1)
    }

    // MARK: Os pedidos

    @Test("A abertura do painel e o botão lançam uma consulta")
    func panelAndButtonRefresh() async {
        #expect(store.panelDidOpen() == .started)
        await eventually("a consulta da abertura do painel") { store.state.lastRefreshAt == listingNow }

        clock.advance(by: 10)
        #expect(store.refreshNow() == .started)
        await eventually("a consulta do botão") { store.state.lastRefreshAt == listingNow.addingTimeInterval(10) }
        #expect(reader.refreshCount == 2)
    }

    @Test("Um pedido feito menos de 10 s depois de uma consulta acabar não lança outra, e a loja di-lo")
    func requestWithinTenSecondsStartsNothing() async {
        store.refreshNow()
        await eventually("a primeira consulta") { store.state.lastRefreshAt != nil }
        let until = listingNow.addingTimeInterval(10)
        #expect(store.requestsHeldUntil == until)

        clock.advance(by: 9.9)
        #expect(store.refreshNow() == .withinInterval(until: until))
        #expect(store.panelDidOpen() == .withinInterval(until: until))
        await settle()
        #expect(reader.refreshCount == 1)

        clock.advance(by: 0.1)
        #expect(store.panelDidOpen() == .started)
        await eventually("a segunda consulta") { reader.refreshCount == 2 }
    }

    @Test("Um pedido depois de uma consulta falhada também espera os 10 s")
    func requestAfterAFailureAlsoWaits() async {
        reader.answer(with: refreshOf([:], failure: .timedOut))
        store.refreshNow()
        await eventually("a consulta falhada") { store.state.lastAttempt != nil }

        clock.advance(by: 5)
        #expect(store.refreshNow() == .withinInterval(until: listingNow.addingTimeInterval(10)))
        await settle()
        #expect(reader.refreshCount == 1)
    }

    @Test("Nunca correm duas consultas ao mesmo tempo")
    func neverTwoRefreshesAtOnce() async {
        reader.hold()
        #expect(store.refreshNow() == .started)
        await eventually("a consulta em curso") { reader.refreshCount == 1 }

        #expect(store.refreshNow() == .alreadyRunning)
        #expect(store.panelDidOpen() == .alreadyRunning)
        // A cadência junta-se à consulta em curso.
        store.start()
        await settle()
        #expect(reader.refreshCount == 1)

        reader.release()
        await eventually("a consulta acabar") { store.state.lastRefreshAt != nil }
        await settle()
        #expect(reader.refreshCount == 1)
        #expect(reader.maxInFlight == 1)
    }

    @Test("Ao acordar, a loja lança uma consulta nova depois de acabar a que vinha de antes de suspender")
    func wakeStartsAFreshRefresh() async {
        reader.hold()
        store.start()
        await eventually("a consulta em curso antes de suspender") { reader.refreshCount == 1 }
        store.macWillSleep()

        clock.advance(by: 3600)
        store.macDidWake()
        await settle()
        // Enquanto a de antes corre, a do acordar não começou.
        #expect(reader.refreshCount == 1)

        reader.release()
        await cadenceRefresh(2)
        let wake = listingNow.addingTimeInterval(3600)
        // A consulta do acordar lê com a hora de depois de acordar.
        #expect(reader.calls == [.refresh(at: listingNow), .refresh(at: wake)])
        #expect(reader.maxInFlight == 1)
        #expect(store.state.lastRefreshAt == wake)

        clock.advance(by: 120)
        await cadenceRefresh(3)
    }

    @Test("Voltar a suspender antes de acabar a consulta de antes não deixa correr a do acordar")
    func sleepingAgainCancelsTheWakeRefresh() async {
        reader.hold()
        store.start()
        await eventually("a consulta em curso antes de suspender") { reader.refreshCount == 1 }
        store.macWillSleep()
        store.macDidWake()
        await settle()
        store.macWillSleep()

        reader.release()
        await eventually("a consulta de antes acabar") { store.state.lastRefreshAt != nil }
        await settle()
        #expect(reader.refreshCount == 1)
        #expect(clock.sleeperCount == 0)
    }

    @Test("Suspender com uma leitura do pool alvo em curso não deixa a cadência consultar a seguir")
    func sleepingDuringATargetPoolReadCancelsTheCadence() async {
        reader.hold()
        let action = Task { await store.readForAction(.work) }
        await eventually("a leitura do pool alvo em curso") { reader.calls.count == 1 }
        store.start()
        await settle()
        store.macWillSleep()

        reader.release()
        _ = await action.value
        await settle()
        #expect(reader.refreshCount == 0)
        #expect(clock.sleeperCount == 0)
    }

    @Test("Ao acordar, uma consulta que já começou depois de acordar serve: não corre outra atrás")
    func wakeJoinsARefreshStartedAfterIt() async {
        store.start()
        await cadenceRefresh(1)
        store.macWillSleep()
        await eventually("a cadência parar") { clock.sleeperCount == 0 }

        clock.advance(by: 3600)
        store.macDidWake()
        store.macDidWake()
        await cadenceRefresh(2)
        await settle()
        #expect(reader.refreshCount == 2)
    }

    // MARK: As leituras de uma ação com efeito

    @Test("A leitura de uma ação não segue a regra dos 10 s e é uma consulta como as outras")
    func actionRefreshIgnoresTheTenSeconds() async {
        store.refreshNow()
        await eventually("a primeira consulta") { store.state.lastRefreshAt != nil }

        clock.advance(by: 3)
        let refresh = await store.refreshForAction()

        let now = listingNow.addingTimeInterval(3)
        #expect(refresh == threePoolsRead())
        #expect(reader.refreshCount == 2)
        // Atualiza a hora da última atualização e conta para os 10 s do botão.
        #expect(store.state.lastRefreshAt == now)
        #expect(store.state.lastAttempt == .succeeded(at: now, incomplete: false))
        clock.advance(by: 9)
        #expect(store.refreshNow() == .withinInterval(until: now.addingTimeInterval(10)))
    }

    @Test("A leitura de uma ação espera pela consulta em curso e lança a sua")
    func actionRefreshWaitsForTheRunningOne() async {
        reader.hold()
        store.refreshNow()
        await eventually("a consulta em curso") { reader.refreshCount == 1 }

        let action = Task { await store.refreshForAction() }
        await settle()
        // Enquanto a primeira corre, a da ação não começou.
        #expect(reader.refreshCount == 1)

        reader.release()
        _ = await action.value
        #expect(reader.refreshCount == 2)
    }

    @Test("A leitura só do pool alvo atualiza esse pool e não conta como consulta")
    func targetPoolReadIsNotARefresh() async throws {
        store.refreshNow()
        await eventually("a primeira consulta") { store.state.lastRefreshAt != nil }
        let others = [Pool.personal, .studio].map { store.state.pools[$0] }

        clock.advance(by: 3)
        let changed = poolRead(.work, accountJSON(name: "claude-rui@example.com", email: "rui@example.com", replacing: ["disabled": "true"]))
        var reads = threePoolsRead().reads
        reads[.work] = changed
        reader.answer(with: .succeeded(reads: reads))
        let read = await store.readForAction(.work)

        let now = listingNow.addingTimeInterval(3)
        #expect(read.listing == changed.listing)
        #expect(read.listing != nil)
        #expect(reader.calls.last == .read(.work, at: now))
        #expect(store.state.pools[.work]?.lastReading?.accounts.map(\.state) == [.disabled])
        #expect(store.state.pools[.work]?.lastReadAt == now)
        #expect([Pool.personal, .studio].map { store.state.pools[$0] } == others)
        // Não é uma consulta: nem a hora, nem a tentativa, nem os 10 s do botão.
        #expect(store.state.lastRefreshAt == listingNow)
        #expect(store.state.lastAttempt == .succeeded(at: listingNow, incomplete: false))
        #expect(store.requestsHeldUntil == listingNow.addingTimeInterval(10))
        #expect(reader.refreshCount == 1)
    }

    @Test("A leitura do pool alvo espera pela consulta em curso")
    func targetPoolReadWaitsForTheRunningOne() async {
        reader.hold()
        store.refreshNow()
        await eventually("a consulta em curso") { reader.calls.count == 1 }

        let action = Task { await store.readForAction(.work) }
        await settle()
        #expect(reader.calls.count == 1)

        reader.release()
        _ = await action.value
        #expect(reader.calls == [.refresh(at: listingNow), .read(.work, at: listingNow)])
    }

    @Test("Uma leitura do pool alvo sem resposta é uma leitura falhada: o pool fica como estava")
    func targetPoolReadWithoutAnAnswerLeavesThePool() async {
        await store.refreshForAction()
        let before = store.state

        clock.advance(by: 3)
        var reads = threePoolsRead().reads
        reads[.work] = .unreachable(.timedOut)
        reader.answer(with: .succeeded(reads: reads))
        let read = await store.readForAction(.work)

        // Sem outro pool lido não se diz que o pool deixou de responder.
        #expect(read == .failed(.timedOut))
        #expect(store.state == before)
        #expect(store.state.pools[.work]?.status == .read)
    }
}
