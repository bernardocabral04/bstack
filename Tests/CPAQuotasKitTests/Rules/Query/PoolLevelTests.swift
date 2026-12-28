import Foundation
import Testing

@testable import CPAQuotasKit

/// Uma conta Claude ativa com a janela geral de 7 dias na percentagem dada.
private func serving(_ address: String = "a…@example.com", _ remaining: Double = 62, pool: Pool = .work) -> Account {
    account(address, pool: pool, windows: [window("7d", remaining: remaining)])
}

/// O estado de um pool lido agora, com a listagem dada.
private func read(_ listing: PoolListing, as status: PoolReadStatus = .read) -> PoolState {
    PoolState(status: status, lastReading: listing, lastReadAt: queryNow)
}

/// A loja com os três pools lidos agora: os dados e, onde nada se diz, um pool
/// sem nada a assinalar, com uma conta só sua.
private func refreshed(_ pools: [Pool: PoolState], lastRefreshAt: Date? = queryNow) -> RefreshState {
    var all: [Pool: PoolState] = [:]
    for pool in Pool.allCases {
        let own = account("o…@example.com", pool: pool, name: "claude-only-\(pool.name)", windows: [window("7d")])
        all[pool] = pools[pool] ?? read(listing(pool, own))
    }
    return RefreshState(pools: all, lastRefreshAt: lastRefreshAt, lastAttempt: nil, sharedAccounts: [])
}

/// O nível do Work quando a loja tem esse estado dele.
private func workLevel(_ state: PoolState) -> PoolLevel? {
    refreshed([.work: state]).levels(at: queryNow)[.work]
}

@Suite("O pool que respondeu em parte")
struct PartialTests {
    @Test("Com uma conta ilegível, o pool é partial")
    func unreadable() {
        #expect(listing(.work, unreadable: 1, serving()).isPartial)
    }

    @Test("Com uma conta de estado desconhecido, o pool é partial")
    func unknownState() {
        #expect(listing(.work, serving(), account("b…@example.com", state: .unknown)).isPartial)
    }

    @Test(
        "Com todas as contas lidas e de estado conhecido, não é",
        arguments: [AccountState.active, .disabled, .needsReauthentication, .tokenExpired, .unavailable, .error])
    func complete(state: AccountState) {
        #expect(listing(.work, serving(), account("b…@example.com", state: state)).isPartial == false)
    }

    @Test("A regra não tem memória: a mesma listagem dá sempre a mesma leitura")
    func noMemory() {
        let partial = listing(.work, unreadable: 1, serving())
        let complete = listing(.work, serving())

        #expect(partial.isPartial)
        #expect(complete.isPartial == false)
        #expect(partial.isPartial)
    }
}

@Suite("O nível do pool")
struct PoolLevelTests {
    @Test("Sem nada a assinalar, o nível é normal")
    func normal() {
        #expect(workLevel(read(listing(.work, serving()))) == .normal)
    }

    @Test(
        "O total de um provider nos 20% ou menos é atenção, e nos 5% ou menos crítico",
        arguments: [(20.5, PoolLevel.normal), (20, .attention), (5.5, .attention), (5, .critical), (0, .critical)])
    func totalThresholds(remaining: Double, level: PoolLevel) {
        #expect(workLevel(read(listing(.work, serving("a…@example.com", remaining)))) == level)
    }

    @Test("É o total que conta, e não cada conta: uma conta nos 3% com outra folgada não sinaliza")
    func totalNotAccount() {
        #expect(workLevel(read(listing(.work, serving("a…@example.com", 3), serving("b…@example.com", 80)))) == .normal)
    }

    @Test("Basta o total de um dos providers")
    func anyProvider() {
        let codex = account("c…@example.com", provider: .codex, windows: [window("secondary", remaining: 4)])

        #expect(workLevel(read(listing(.work, serving(), codex))) == .critical)
    }

    @Test("O nível conta as medições antigas, tal como o total as mostra")
    func oldReadingsCount() {
        let old = account(windows: [window("7d", remaining: 12, observedAgo: 2 * day)])

        #expect(workLevel(read(listing(.work, old))) == .attention)
    }

    @Test("Nenhuma conta de um provider pode servir: crítico")
    func noAccountCanServe() {
        let codex = account("c…@example.com", provider: .codex, state: .tokenExpired)

        #expect(workLevel(read(listing(.work, serving(), codex))) == .critical)
    }

    @Test("Um provider sem contas no pool não sinaliza")
    func providerWithoutAccounts() {
        #expect(workLevel(read(listing(.work, serving()))) == .normal)
    }

    @Test("O pool que deixou de responder é crítico, com ou sem última leitura")
    func unreachable() {
        #expect(workLevel(read(listing(.work, serving()), as: .unreachable)) == .critical)
        #expect(workLevel(PoolState(status: .unreachable, lastReading: nil, lastReadAt: nil)) == .critical)
    }

    @Test(
        "Uma conta que precisa de um gesto, havendo outra que serve, é atenção",
        arguments: [AccountState.tokenExpired, .needsReauthentication, .unavailable, .error])
    func accountNeedingAttention(state: AccountState) {
        #expect(workLevel(read(listing(.work, serving(), account("b…@example.com", state: state)))) == .attention)
    }

    @Test("O pool que respondeu em parte é atenção")
    func partial() {
        #expect(workLevel(read(listing(.work, unreadable: 1, serving()), as: .partial)) == .attention)
        let unknown = listing(.work, serving(), account("b…@example.com", state: .unknown))
        #expect(workLevel(read(unknown, as: .partial)) == .attention)
    }

    @Test(
        "O pool sem acesso é atenção, seja qual for a razão",
        arguments: [
            NoAccessReason.noKey, .keyRejected, .blocked(until: queryNow.addingTimeInterval(hour)),
            .managementAPIOff, .oldVersion, .unexpectedResponse,
        ])
    func noAccess(reason: NoAccessReason) {
        #expect(workLevel(PoolState(status: .noAccess(reason), lastReading: nil, lastReadAt: nil)) == .attention)
    }

    @Test("Uma conta desativada não sinaliza nada")
    func disabledAccount() {
        #expect(workLevel(read(listing(.work, serving(), account("b…@example.com", state: .disabled)))) == .normal)
    }

    @Test("Uma pausa por modelo não sinaliza nada")
    func modelPause() {
        let paused = account(
            pauses: [ModelPause(model: "model-x", until: queryNow.addingTimeInterval(hour), httpStatus: 429)],
            windows: [window("7d", remaining: 62)])

        #expect(workLevel(read(listing(.work, paused))) == .normal)
    }

    @Test("Uma medição antiga, com o total folgado, não sinaliza nada")
    func oldReading() {
        let old = account(windows: [window("7d", remaining: 62, observedAgo: 2 * day)])

        #expect(workLevel(read(listing(.work, old))) == .normal)
    }

    @Test("Uma janela nos 3% que não é a do total não sinaliza")
    func otherWindows() {
        let tight = account(windows: [
            window("5h", duration: 5 * hour, remaining: 3, resetIn: hour), window("7d", remaining: 62),
        ])

        #expect(workLevel(read(listing(.work, tight))) == .normal)
    }

    @Test("Um total «at least» não sinaliza por quota")
    func atLeast() {
        #expect(workLevel(read(listing(.work, serving("a…@example.com", 4), account("b…@example.com")))) == .normal)
    }

    @Test("Um total «No reading» não sinaliza por quota: fica o nível que os estados das contas derem")
    func noReading() {
        #expect(workLevel(read(listing(.work, account("a…@example.com")))) == .normal)
        let expired = account("b…@example.com", state: .tokenExpired)
        #expect(workLevel(read(listing(.work, account("a…@example.com"), expired))) == .attention)
    }

    @Test("Num pool de versão desconhecida o nível não muda")
    func unknownVersion() {
        #expect(workLevel(read(listing(.work, version: nil, serving()))) == .normal)
        #expect(workLevel(read(listing(.work, version: nil, serving("a…@example.com", 12)))) == .attention)
    }

    @Test("Vale a situação mais grave")
    func gravest() {
        let pool = listing(.work, unreadable: 1, serving("a…@example.com", 3), account("b…@example.com", state: .error))

        #expect(workLevel(read(pool, as: .partial)) == .critical)
    }

    @Test("Cada pool tem o seu nível")
    func perPool() {
        let state = refreshed([
            .personal: read(listing(.personal, serving("a…@example.com", 12, pool: .personal))),
            .studio: PoolState(status: .unreachable, lastReading: nil, lastReadAt: nil),
        ])

        #expect(state.levels(at: queryNow) == [.personal: .attention, .work: .normal, .studio: .critical])
    }

    @Test("A conta partilhada conta com a medição mais recente de todos os pools")
    func sharedAccount() {
        func shared(_ pool: Pool, _ remaining: Double, observedAgo: TimeInterval) -> Account {
            account(
                "s…@example.com", pool: pool, name: "claude-shared",
                windows: [window("7d", remaining: remaining, observedAgo: observedAgo)])
        }
        let state = refreshed([
            .personal: read(listing(.personal, shared(.personal, 70, observedAgo: hour))),
            .work: read(listing(.work, shared(.work, 4, observedAgo: minute))),
        ])

        #expect(state.levels(at: queryNow) == [.personal: .critical, .work: .critical, .studio: .normal])
    }
}

@Suite("Sem dados atuais")
struct NoCurrentDataTests {
    @Test("Antes da primeira consulta bem-sucedida, todos os pools estão sem dados atuais")
    func beforeTheFirstRefresh() {
        #expect(RefreshState().levels(at: queryNow) == [
            .personal: .noCurrentData, .work: .noCurrentData, .studio: .noCurrentData,
        ])
    }

    @Test("Com a última consulta bem-sucedida há mais de 10 minutos, substitui o nível de todos os pools")
    func olderThanTenMinutes() {
        let state = refreshed(
            [.work: PoolState(status: .unreachable, lastReading: nil, lastReadAt: nil)],
            lastRefreshAt: queryNow.addingTimeInterval(-(10 * minute + 1)))

        #expect(state.levels(at: queryNow) == [
            .personal: .noCurrentData, .work: .noCurrentData, .studio: .noCurrentData,
        ])
    }

    @Test("Com 10 minutos certos, os níveis ainda valem")
    func exactlyTenMinutes() {
        let state = refreshed(
            [.work: PoolState(status: .unreachable, lastReading: nil, lastReadAt: nil)],
            lastRefreshAt: queryNow.addingTimeInterval(-10 * minute))

        #expect(state.levels(at: queryNow) == [.personal: .normal, .work: .critical, .studio: .normal])
    }

    @Test("Um pool de que nenhuma leitura disse nada fica sem dados atuais, com os outros no seu nível")
    func poolNeverTold() {
        let own = account("o…@example.com", pool: .work, windows: [window("7d")])
        let state = RefreshState(pools: [.work: read(listing(.work, own))], lastRefreshAt: queryNow)

        #expect(state.levels(at: queryNow) == [
            .personal: .noCurrentData, .work: .normal, .studio: .noCurrentData,
        ])
    }

    @Test("A mesma loja passa a sem dados atuais só por a hora dada andar")
    func followsTheGivenTime() {
        let state = refreshed([:])

        #expect(state.hasCurrentData(at: queryNow.addingTimeInterval(9 * minute)))
        #expect(state.hasCurrentData(at: queryNow.addingTimeInterval(11 * minute)) == false)
        #expect(state.levels(at: queryNow.addingTimeInterval(11 * minute))[.work] == .noCurrentData)
    }
}
