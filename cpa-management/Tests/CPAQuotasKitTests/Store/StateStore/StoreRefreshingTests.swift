import Foundation
import Testing

@testable import CPAQuotasKit

@MainActor
@Suite("O sinal «consulta em curso» da loja", .timeLimit(.minutes(1)))
struct StoreRefreshingTests {
    let clock = FakeClock()
    let reader = FakeReader(threePoolsRead())
    let store: StateStore

    init() {
        store = StateStore(reader: reader, clock: clock)
    }

    @Test("Antes de qualquer consulta não há nenhuma em curso")
    func nothingRunsAtLaunch() {
        #expect(store.isRefreshing == false)
    }

    @Test("Uma consulta está em curso desde o pedido até o que veio ficar guardado")
    func refreshingFromTheRequestUntilTheReadingIsKept() async {
        reader.hold()
        #expect(store.refreshNow() == .started)
        #expect(store.isRefreshing)
        await eventually("a consulta chegar ao leitor") { reader.refreshCount == 1 }
        #expect(store.isRefreshing)
        #expect(store.state.lastRefreshAt == nil)

        reader.release()
        await eventually("a consulta acabar") { !store.isRefreshing }
        #expect(store.state.lastRefreshAt == listingNow)
    }

    @Test("Uma consulta falhada também deixa de estar em curso")
    func aFailedRefreshEndsToo() async {
        reader.answer(with: refreshOf([:], failure: .timedOut))
        reader.hold()
        store.refreshNow()
        #expect(store.isRefreshing)

        reader.release()
        await eventually("a consulta falhada acabar") { !store.isRefreshing }
        #expect(store.state.lastAttempt == .failed(.timedOut, at: listingNow))
    }

    @Test("A consulta da cadência e a de uma ação também contam")
    func cadenceAndActionRefreshesCount() async {
        reader.hold()
        store.start()
        await eventually("a consulta da cadência em curso") { store.isRefreshing }
        reader.release()
        await eventually("a consulta da cadência acabar") { !store.isRefreshing }

        reader.hold()
        let action = Task { await store.refreshForAction() }
        await eventually("a consulta da ação em curso") { store.isRefreshing }
        reader.release()
        _ = await action.value
        #expect(store.isRefreshing == false)
    }

    @Test("A leitura só do pool alvo de uma ação não é uma consulta em curso")
    func aTargetPoolReadIsNotARefresh() async {
        reader.hold()
        let action = Task { await store.readForAction(.work) }
        await eventually("a leitura do pool alvo em curso") { reader.calls.count == 1 }
        #expect(store.isRefreshing == false)

        reader.release()
        _ = await action.value
        #expect(store.isRefreshing == false)
    }
}
