import Testing

@testable import CPAQuotasKit

@Suite("Como o rodapé diz que a consulta decorre")
struct RefreshIndicationTests {
    @Test("Com movimento, o símbolo de atualizar roda e o texto não muda")
    func withMotionTheSymbolSpins() {
        #expect(RefreshIndication(isRefreshing: true, reduceMotion: false) == .spinningSymbol)
    }

    @Test("Com «Reduzir movimento», o símbolo fica parado e o rodapé diz «Updating…»")
    func withReduceMotionTheFooterSaysUpdating() {
        #expect(RefreshIndication(isRefreshing: true, reduceMotion: true) == .updatingText)
        #expect(RefreshIndication.updating == "Updating…")
    }

    @Test("O símbolo de atualizar só se oferece sem consulta em curso e fora dos 10 s em que um pedido não lança outra")
    func theRefreshSymbolIsDimWhileRefreshingOrHeld() {
        #expect(RefreshIndication.offersRefresh(isRefreshing: false, canRequest: true))
        #expect(!RefreshIndication.offersRefresh(isRefreshing: true, canRequest: true))
        #expect(!RefreshIndication.offersRefresh(isRefreshing: false, canRequest: false))
        // Uma consulta da cadência dentro dos 10 s: continua apagado.
        #expect(!RefreshIndication.offersRefresh(isRefreshing: true, canRequest: false))
    }

    @Test("Sem consulta em curso não há nada a dizer, com ou sem «Reduzir movimento»")
    func nothingWithoutARefresh() {
        #expect(RefreshIndication(isRefreshing: false, reduceMotion: false) == .none)
        #expect(RefreshIndication(isRefreshing: false, reduceMotion: true) == .none)
    }
}
