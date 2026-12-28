import Foundation
import Testing

@testable import CPAQuotasKit

// `window`, `account` e `listing` são os de `QueryTestSupport.swift`.

/// A leitura de um pool com uma conta Claude e as janelas dadas, feita à hora dada.
private func poolState(_ pool: Pool, readAt: Date, windows: [QuotaWindow]) -> PoolState {
    PoolState(
        status: .read, lastReading: listing(pool, account(pool: pool, windows: windows)), lastReadAt: readAt)
}

/// A loja depois de uma consulta bem-sucedida à hora dada.
private func refreshed(at readAt: Date = panelNow) -> RefreshState {
    let windows = [
        window("5h", duration: 5 * hour, remaining: 62, observedAgo: 5 * minute, resetIn: 2 * hour, now: readAt),
        window("7d", remaining: 44, observedAgo: 5 * minute, resetIn: 3 * day, now: readAt),
    ]
    return RefreshState(
        pools: Dictionary(
            uniqueKeysWithValues: Pool.allCases.map { ($0, poolState($0, readAt: readAt, windows: windows)) }),
        lastRefreshAt: readAt, lastAttempt: .succeeded(at: readAt, incomplete: false))
}

@Suite("O que o painel mostra do que a loja sabe")
struct PanelContentTests {
    @Test("depois de arrancar, antes de a primeira consulta acabar, não há dados nem motivo")
    func beforeTheFirstRefreshThereIsNoDataAndNoReason() {
        let content = PanelContent(state: RefreshState(), at: panelNow)
        #expect(content.hasNoData)
        #expect(content.pools.isEmpty)
        #expect(content.updatedAt == nil)
        #expect(content.failedRefresh == nil)
    }

    @Test("uma consulta falhada sem nunca ter havido uma bem-sucedida não tem dados, e diz quando e porquê")
    func aFailedFirstRefreshHasNoDataAndAReason() {
        let state = RefreshState(lastAttempt: .failed(.timedOut, at: panelNow))
        let content = PanelContent(state: state, at: panelNow.addingTimeInterval(30))
        #expect(content.hasNoData)
        #expect(content.pools.isEmpty)
        #expect(content.failedRefresh == PanelContent.FailedAttempt(failure: .timedOut, at: panelNow))
    }

    @Test("sem dados, é o corpo do painel que diz a falha; com dados, é o rodapé")
    func theFailureIsSaidOnceInTheBodyOrInTheFooter() {
        let failedAt = panelNow.addingTimeInterval(2 * minute)
        let failure = PanelContent.FailedAttempt(failure: .timedOut, at: failedAt)

        let never = PanelContent(state: RefreshState(lastAttempt: .failed(.timedOut, at: failedAt)), at: failedAt)
        #expect(never.failureUnderNoData == failure)
        #expect(never.failureInFooter == nil)

        var state = refreshed()
        state.lastAttempt = .failed(.timedOut, at: failedAt)
        let after = PanelContent(state: state, at: failedAt)
        #expect(after.failureUnderNoData == nil)
        #expect(after.failureInFooter == failure)

        let fine = PanelContent(state: refreshed(), at: panelNow)
        #expect(fine.failureUnderNoData == nil)
        #expect(fine.failureInFooter == nil)
    }

    @Test("sem dados, só os pools sem acesso têm faixa: a consulta falhada regista-os")
    func withoutDataOnlyPoolsWithoutAccessAreShown() {
        let state = RefreshState(
            pools: [.work: PoolState(status: .noAccess(.keyRejected), lastReading: nil, lastReadAt: nil)],
            lastAttempt: .failed(.noConnection, at: panelNow))
        let content = PanelContent(state: state, at: panelNow)
        #expect(content.hasNoData)
        #expect(content.pools.map(\.pool) == [.work])
        #expect(content.pools.first?.status == .noAccess(.keyRejected))
        #expect(content.pools.first?.providers.isEmpty == true)
    }

    @Test("uma consulta bem-sucedida mostra os três pools e a hora, sem consulta falhada")
    func aSuccessfulRefreshShowsThePoolsAndTheTime() {
        let content = PanelContent(state: refreshed(), at: panelNow)
        #expect(!content.hasNoData)
        #expect(content.pools.map(\.pool) == [.personal, .work, .studio])
        #expect(content.updatedAt == panelNow)
        #expect(content.failedRefresh == nil)
    }

    @Test("numa consulta falhada fica a última bem-sucedida, com a sua hora, e a falha com a dela")
    func aFailedRefreshKeepsTheLastSuccessfulOne() {
        var state = refreshed()
        let failedAt = panelNow.addingTimeInterval(2 * minute)
        state.lastAttempt = .failed(.noConnection, at: failedAt)
        let content = PanelContent(state: state, at: failedAt)
        #expect(!content.hasNoData)
        #expect(content.pools == PanelContent(state: refreshed(), at: failedAt).pools)
        #expect(content.updatedAt == panelNow)
        #expect(content.failedRefresh == PanelContent.FailedAttempt(failure: .noConnection, at: failedAt))
    }

    @Test("os estados das medições acompanham o relógio depois de uma consulta falhada")
    func readingStatesFollowTheClockAfterAFailedRefresh() {
        var state = refreshed()
        state.lastAttempt = .failed(.timedOut, at: panelNow.addingTimeInterval(2 * minute))

        func states(at now: Date) -> [ReadingState] {
            PanelContent(state: state, at: now).pools[0].providers[0].accounts[0].windows.map(\.state)
        }
        #expect(states(at: panelNow.addingTimeInterval(2 * minute)) == [.current, .current])
        // A reposição da janela de 5h passou sem medição nova.
        #expect(states(at: panelNow.addingTimeInterval(3 * hour)) == [.resetWithoutReading, .current])
        // A medição da janela de 7 dias passou das 24 horas.
        #expect(states(at: panelNow.addingTimeInterval(25 * hour)) == [.resetWithoutReading, .old(clockMismatch: false)])
    }

    @Test("o painel mostra só o pool do separador escolhido")
    func thePanelShowsOnlyTheChosenPool() {
        let content = PanelContent(state: refreshed(), at: panelNow)
        for pool in Pool.allCases {
            #expect(content.shown(pool)?.pool == pool)
        }
    }

    @Test("sem dados, o separador de um pool que nenhuma leitura mostrou fica vazio por baixo")
    func withoutDataTheTabOfAPoolNotShownIsEmpty() {
        let state = RefreshState(
            pools: [.work: PoolState(status: .noAccess(.keyRejected), lastReading: nil, lastReadAt: nil)],
            lastAttempt: .failed(.noConnection, at: panelNow))
        let content = PanelContent(state: state, at: panelNow)
        #expect(content.shown(.personal) == nil)
        #expect(content.shown(.work)?.status == .noAccess(.keyRejected))
        #expect(content.shown(.studio) == nil)
    }

    @Test("em «sem dados atuais» as colunas apagam-se e as linhas ficam")
    func withoutCurrentDataTheColumnsGoOutAndTheRowsStay() {
        let content = PanelContent(state: refreshed(), at: panelNow.addingTimeInterval(11 * minute))
        #expect(content.pools.map(\.level) == [.noCurrentData, .noCurrentData, .noCurrentData])
        #expect(content.pools.map { $0.providers.flatMap(\.accounts).count } == [1, 1, 1])
        #expect(content.updatedAt == panelNow)
    }
}
