import Foundation
import Testing

@testable import CPAQuotasKit

@MainActor
@Suite("O que a loja guarda")
struct StoreReadingsTests {
    let clock = FakeClock()

    private func store(_ refresh: Refresh) -> (StateStore, FakeReader) {
        let reader = FakeReader(refresh)
        return (StateStore(reader: reader, clock: clock), reader)
    }

    @Test("Depois de arrancar não há dados até à primeira consulta")
    func noDataAfterLaunch() {
        let (store, reader) = store(threePoolsRead())

        #expect(store.state == RefreshState())
        #expect(store.state.pools.isEmpty)
        #expect(store.state.lastRefreshAt == nil)
        #expect(store.state.lastAttempt == nil)
        #expect(reader.calls.isEmpty)
    }

    @Test("Uma consulta deixa a última leitura de cada pool, a hora e o resultado da tentativa")
    func refreshKeepsEachPoolsReading() async {
        let (store, reader) = store(threePoolsRead())
        clock.advance(by: 30)

        await store.refreshForAction()

        let now = listingNow.addingTimeInterval(30)
        #expect(reader.calls == [.refresh(at: now)])
        #expect(store.state.lastRefreshAt == now)
        #expect(store.state.lastAttempt == .succeeded(at: now, incomplete: false))
        for pool in Pool.allCases {
            #expect(store.state.pools[pool]?.status == .read)
            #expect(store.state.pools[pool]?.lastReadAt == now)
            #expect(store.state.pools[pool]?.lastReading?.accounts.count == 1)
        }
    }

    @Test("Uma consulta falhada deixa as últimas leituras e a hora da última atualização")
    func failedRefreshLeavesLastReadings() async {
        let (store, reader) = store(threePoolsRead())
        await store.refreshForAction()
        let before = store.state

        clock.advance(by: 120)
        reader.answer(with: refreshOf([:], failure: .timedOut))
        await store.refreshForAction()

        #expect(store.state.lastAttempt == .failed(.timedOut, at: listingNow.addingTimeInterval(120)))
        #expect(store.state.lastRefreshAt == listingNow)
        #expect(store.state.pools == before.pools)
    }

    @Test("Uma consulta falhada antes de qualquer leitura deixa a loja sem dados, com a razão")
    func failedFirstRefresh() async {
        let (store, _) = store(refreshOf([:], failure: .noKeys))

        await store.refreshForAction()

        #expect(store.state.pools.isEmpty)
        #expect(store.state.lastRefreshAt == nil)
        #expect(store.state.lastAttempt == .failed(.noKeys, at: listingNow))
    }

    // MARK: Os pools sem acesso numa consulta falhada

    @Test("Numa consulta falhada, um pool sem acesso fica com esse estado, sem contas e em atenção, e um que não respondeu fica como estava")
    func failedRefreshRecordsNoAccessPools() async {
        let (store, reader) = store(threePoolsRead())
        await store.refreshForAction()
        let before = store.state

        clock.advance(by: 120)
        reader.answer(
            with: failedRefresh(
                .noConnection,
                [
                    .personal: .failed(.noConnection), .work: .noAccess(.keyRejected),
                    .studio: .noAccess(.managementAPIOff),
                ]))
        await store.refreshForAction()

        let now = listingNow.addingTimeInterval(120)
        #expect(
            store.state.pools[.work] == PoolState(status: .noAccess(.keyRejected), lastReading: nil, lastReadAt: nil))
        #expect(
            store.state.pools[.studio]
                == PoolState(status: .noAccess(.managementAPIOff), lastReading: nil, lastReadAt: nil))
        // O pool que não respondeu não passa a «deixou de responder».
        #expect(store.state.pools[.personal] == before.pools[.personal])
        #expect(store.state.pools[.personal]?.status == .read)
        // «Updated …» não muda, e a tentativa diz a razão da consulta falhada.
        #expect(store.state.lastRefreshAt == listingNow)
        #expect(store.state.lastAttempt == .failed(.noConnection, at: now))
        #expect(
            store.state.levels(at: now) == [.personal: .normal, .work: .attention, .studio: .attention])
    }

    @Test("Uma consulta falhada antes de qualquer leitura regista os pools sem acesso e não conta para «sem dados atuais»")
    func failedFirstRefreshRecordsNoAccessPools() async {
        let (store, _) = store(
            failedRefresh(
                .noKeys,
                [
                    .personal: .noAccess(.noKey), .work: .noAccess(.keyRejected),
                    .studio: .noAccess(.blocked(until: listingNow.addingTimeInterval(1800))),
                ]))

        await store.refreshForAction()

        #expect(store.state.pools == [
            .personal: PoolState(status: .noAccess(.noKey), lastReading: nil, lastReadAt: nil),
            .work: PoolState(status: .noAccess(.keyRejected), lastReading: nil, lastReadAt: nil),
            .studio: PoolState(
                status: .noAccess(.blocked(until: listingNow.addingTimeInterval(1800))), lastReading: nil,
                lastReadAt: nil),
        ])
        #expect(store.state.lastAttempt == .failed(.noKeys, at: listingNow))
        // Não houve consulta bem-sucedida: continua sem dados atuais.
        #expect(store.state.lastRefreshAt == nil)
        #expect(!store.state.hasCurrentData(at: listingNow))
        #expect(Set(store.state.levels(at: listingNow).values) == [.noCurrentData])
    }

    @Test("Uma consulta falhada com um pool sem acesso não renova os dados atuais: aos 10 minutos da última bem-sucedida já não os há")
    func failedRefreshDoesNotRenewCurrentData() async {
        let (store, reader) = store(threePoolsRead())
        await store.refreshForAction()

        clock.advance(by: 601)
        reader.answer(with: failedRefresh(.timedOut, [.work: .noAccess(.oldVersion)]))
        await store.refreshForAction()

        #expect(store.state.pools[.work]?.status == .noAccess(.oldVersion))
        #expect(!store.state.hasCurrentData(at: clock.now))
    }

    @Test("A loja guarda a última leitura de um pool que ficou sem acesso numa consulta falhada, para quando voltar a ser lido")
    func noAccessInAFailedRefreshKeepsTheLastReading() async {
        let rui = (name: "claude-rui@example.com", email: "rui@example.com")
        let work = poolRead(
            .work, accountWithReading(name: rui.name, email: rui.email, used: 40, observedAt: "2026-12-16T11:00:00Z"))
        let (store, reader) = store(refreshOf([.work: work]))
        await store.refreshForAction()
        let lastReading = store.state.pools[.work]?.lastReading

        clock.advance(by: 120)
        reader.answer(with: failedRefresh(.timedOut, [.work: .noAccess(.managementAPIOff)]))
        await store.refreshForAction()
        #expect(
            store.state.pools[.work]
                == PoolState(status: .noAccess(.managementAPIOff), lastReading: nil, lastReadAt: nil))

        // Se o pool deixar de responder, a última leitura volta com a sua hora.
        clock.advance(by: 120)
        reader.answer(with: refreshOf([.personal: poolRead(.personal, accountJSON())]))
        await store.refreshForAction()
        #expect(lastReading != nil)
        #expect(
            store.state.pools[.work]
                == PoolState(status: .unreachable, lastReading: lastReading, lastReadAt: listingNow))

        // Lido outra vez sem medição: fica a que a loja já tinha.
        reader.answer(with: refreshOf([.work: poolRead(.work, accountJSON(name: rui.name, email: rui.email))]))
        await store.refreshForAction()
        #expect(readings(of: .work, in: store) == [60])
    }

    @Test("Um pool sem acesso numa consulta falhada sai das contas partilhadas")
    func noAccessInAFailedRefreshLeavesTheSharedAccounts() async {
        let shared = accountJSON(name: "codex-eva@example.com", provider: "codex", email: "eva@example.com")
        let (store, reader) = store(
            refreshOf([
                .personal: poolRead(.personal, shared), .work: poolRead(.work, shared),
                .studio: poolRead(.studio, shared),
            ]))
        await store.refreshForAction()

        reader.answer(with: failedRefresh(.timedOut, [.work: .noAccess(.keyRejected)]))
        await store.refreshForAction()

        #expect(store.state.sharedAccounts.map(\.pools) == [[.personal, .studio]])
    }

    @Test("Um pool que deixou de responder fica com a sua última leitura")
    func unreachablePoolKeepsItsLastReading() async {
        let (store, reader) = store(threePoolsRead())
        await store.refreshForAction()
        let lastReading = store.state.pools[.work]?.lastReading

        clock.advance(by: 120)
        var reads = threePoolsRead().reads
        reads[.work] = .unreachable(.noConnection)
        reader.answer(with: .succeeded(reads: reads))
        await store.refreshForAction()

        let now = listingNow.addingTimeInterval(120)
        #expect(store.state.lastAttempt == .succeeded(at: now, incomplete: true))
        #expect(store.state.pools[.work]?.status == .unreachable)
        #expect(store.state.pools[.work]?.lastReading == lastReading)
        #expect(lastReading != nil)
        #expect(store.state.pools[.work]?.lastReadAt == listingNow)
        #expect(store.state.pools[.personal]?.lastReadAt == now)
    }

    @Test("Um pool nunca lido desde o arranque não tem leitura")
    func neverReadPoolHasNoReading() async {
        var reads = threePoolsRead().reads
        reads[.work] = .unreachable(.timedOut)
        reads[.studio] = .noAccess(.keyRejected)
        let (store, _) = store(.succeeded(reads: reads))

        await store.refreshForAction()

        #expect(store.state.pools[.work] == PoolState(status: .unreachable, lastReading: nil, lastReadAt: nil))
        #expect(
            store.state.pools[.studio]
                == PoolState(status: .noAccess(.keyRejected), lastReading: nil, lastReadAt: nil))
        #expect(store.state.pools[.personal]?.lastReading != nil)
    }

    @Test("Um pool que respondeu em parte fica com o que veio dele")
    func partialPoolKeepsWhatCame() async throws {
        var reads = threePoolsRead().reads
        let body = listingBody(accountJSON(), accountJSON(name: "claude-rui@example.com", removing: ["status"]))
        reads[.work] = .partial(try listing(body, pool: .work))
        let (store, _) = store(.succeeded(reads: reads))

        await store.refreshForAction()

        #expect(store.state.pools[.work]?.status == .partial)
        #expect(store.state.pools[.work]?.lastReading?.accounts.count == 1)
        #expect(store.state.lastAttempt == .succeeded(at: listingNow, incomplete: true))
    }

    // MARK: A medição mais recente

    @Test("A loja guarda a medição mais recente já vista de cada janela de cada conta")
    func keepsTheMostRecentReading() async {
        let (store, reader) = store(
            refreshOf([.work: poolRead(.work, accountWithReading(used: 40, observedAt: "2026-12-16T11:00:00Z"))]))
        await store.refreshForAction()
        #expect(readings(of: .work, in: store) == [60])

        // O pool reiniciou: a conta vem sem medição, e fica a que a loja já tinha.
        reader.answer(with: refreshOf([.work: poolRead(.work, accountJSON())]))
        await store.refreshForAction()
        #expect(readings(of: .work, in: store) == [60])

        // Uma medição mais velha do que a guardada não a troca.
        reader.answer(
            with: refreshOf([.work: poolRead(.work, accountWithReading(used: 10, observedAt: "2026-12-16T10:00:00Z"))]))
        await store.refreshForAction()
        #expect(readings(of: .work, in: store) == [60])

        // Uma mais recente troca.
        reader.answer(
            with: refreshOf([.work: poolRead(.work, accountWithReading(used: 75, observedAt: "2026-12-16T11:30:00Z"))]))
        await store.refreshForAction()
        #expect(readings(of: .work, in: store) == [25])
    }

    @Test("A medição guardada sai quando a conta sai do pool")
    func forgetsAnAccountThatLeftThePool() async {
        let (store, reader) = store(
            refreshOf([.work: poolRead(.work, accountWithReading(used: 40, observedAt: "2026-12-16T11:00:00Z"))]))
        await store.refreshForAction()

        reader.answer(
            with: refreshOf([.work: poolRead(.work, accountJSON(name: "claude-rui@example.com", email: "rui@example.com"))]))
        await store.refreshForAction()
        // A conta volta ao pool sem medição: a antiga já não existe.
        reader.answer(with: refreshOf([.work: poolRead(.work, accountJSON())]))
        await store.refreshForAction()

        #expect(readings(of: .work, in: store) == [])
    }

    @Test("A medição guardada fica quando a conta passa a ilegível: não se sabe se saiu do pool")
    func keepsReadingsWhileAnAccountIsUnreadable() async throws {
        let (store, reader) = store(
            refreshOf([.work: poolRead(.work, accountWithReading(used: 40, observedAt: "2026-12-16T11:00:00Z"))]))
        await store.refreshForAction()

        let unreadable = listingBody(accountJSON(removing: ["status"]))
        reader.answer(with: refreshOf([.work: .partial(try listing(unreadable, pool: .work))]))
        await store.refreshForAction()
        #expect(store.state.pools[.work]?.lastReading?.accounts.isEmpty == true)

        reader.answer(with: refreshOf([.work: poolRead(.work, accountJSON())]))
        await store.refreshForAction()
        #expect(readings(of: .work, in: store) == [60])
    }

    @Test("A memória não sobrevive ao arranque: uma conta parada desde que o pool reiniciou fica sem medição")
    func freshStoreHasNoReadingForAnIdleAccount() async {
        // Uma loja nova, como a de uma app acabada de arrancar, e um pool que
        // reiniciou: a conta vem sem medição até servir um pedido.
        let (store, reader) = store(refreshOf([.work: poolRead(.work, accountJSON())]))
        await store.refreshForAction()
        #expect(store.state.pools[.work]?.lastReading?.accounts.count == 1)
        #expect(readings(of: .work, in: store) == [])

        reader.answer(
            with: refreshOf([.work: poolRead(.work, accountWithReading(used: 12, observedAt: "2026-12-16T11:59:00Z"))]))
        await store.refreshForAction()
        #expect(readings(of: .work, in: store) == [88])
    }

    @Test("Uma conta ilegível num pool não segura as medições de quem saiu de outro pool")
    func forgettingIsSuspendedPerPool() async throws {
        let unreadable = PoolRead.partial(try listing(listingBody(accountJSON(removing: ["status"])), pool: .personal))
        func rui(used: Double? = nil) -> String {
            let (name, email) = ("claude-rui@example.com", "rui@example.com")
            return used.map { accountWithReading(name: name, email: email, used: $0, observedAt: "2026-12-16T11:00:00Z") }
                ?? accountJSON(name: name, email: email)
        }
        let (store, reader) = store(refreshOf([.personal: unreadable, .work: poolRead(.work, rui(used: 40))]))
        await store.refreshForAction()
        #expect(readings(of: .work, in: store) == [60])

        // A conta sai do Work, lido por inteiro, com o Personal ainda com uma conta ilegível.
        reader.answer(with: refreshOf([.personal: unreadable, .work: poolRead(.work, accountJSON())]))
        await store.refreshForAction()
        reader.answer(with: refreshOf([.personal: unreadable, .work: poolRead(.work, rui())]))
        await store.refreshForAction()

        #expect(readings(of: .work, in: store) == [])
    }

    @Test("Um pool que fica sem acesso deixa de ter leitura, e as medições das suas contas ficam")
    func noAccessPoolHasNoReading() async {
        let personal = poolRead(.personal, accountJSON())
        let work = poolRead(.work, accountWithReading(name: "claude-rui@example.com", email: "rui@example.com", used: 40, observedAt: "2026-12-16T11:00:00Z"))
        let (store, reader) = store(refreshOf([.personal: personal, .work: work]))
        await store.refreshForAction()

        reader.answer(with: refreshOf([.personal: personal, .work: .noAccess(.keyRejected)]))
        await store.refreshForAction()
        #expect(
            store.state.pools[.work] == PoolState(status: .noAccess(.keyRejected), lastReading: nil, lastReadAt: nil))

        // As contas não saíram do pool: quando o acesso volta, a medição ainda lá está.
        reader.answer(
            with: refreshOf([
                .personal: personal,
                .work: poolRead(.work, accountJSON(name: "claude-rui@example.com", email: "rui@example.com")),
            ]))
        await store.refreshForAction()
        #expect(readings(of: .work, in: store) == [60])
    }

    @Test("A medição guardada fica enquanto o pool não responde")
    func keepsReadingsWhileThePoolIsUnreachable() async {
        let personal = poolRead(.personal, accountJSON())
        let (store, reader) = store(
            refreshOf([
                .personal: personal,
                .work: poolRead(.work, accountWithReading(name: "claude-rui@example.com", email: "rui@example.com", used: 40, observedAt: "2026-12-16T11:00:00Z")),
            ]))
        await store.refreshForAction()

        reader.answer(with: refreshOf([.personal: personal]))
        await store.refreshForAction()
        reader.answer(
            with: refreshOf([
                .personal: personal,
                .work: poolRead(.work, accountJSON(name: "claude-rui@example.com", email: "rui@example.com")),
            ]))
        await store.refreshForAction()

        #expect(readings(of: .work, in: store) == [60])
    }

    // MARK: A conta partilhada

    @Test("Uma conta partilhada tem em cada pool a mesma medição, a mais recente de todos os pools")
    func sharedAccountHasOneReading() async {
        let name = "codex-eva@example.com"
        func shared(used: Double, observedAt: String) -> String {
            accountWithReading(name: name, provider: "codex", email: "eva@example.com", used: used, observedAt: observedAt)
        }
        let (store, _) = store(
            refreshOf([
                .personal: poolRead(.personal, shared(used: 20, observedAt: "2026-12-16T09:00:00Z")),
                .work: poolRead(.work, shared(used: 55, observedAt: "2026-12-16T11:00:00Z")),
                .studio: poolRead(
                    .studio, accountJSON(name: name, provider: "codex", email: "eva@example.com")),
            ]))

        await store.refreshForAction()

        for pool in Pool.allCases {
            #expect(readings(of: pool, in: store) == [45])
        }
        #expect(store.state.sharedAccounts == [
            SharedAccount(provider: .codex, credentialName: CredentialName(name), pools: Pool.allCases)
        ])
        let account = store.state.pools[.work]!.lastReading!.accounts[0]
        #expect(store.state.pools(sharing: account) == Pool.allCases)
    }

    @Test("As contas partilhadas vêm dos pools que mostram contas: um pool sem acesso fica de fora, um que deixou de responder não")
    func sharedAccountsComeFromThePoolsThatShowAccounts() async {
        let name = "codex-eva@example.com"
        let shared = accountJSON(name: name, provider: "codex", email: "eva@example.com")
        let everywhere = refreshOf([
            .personal: poolRead(.personal, shared), .work: poolRead(.work, shared),
            .studio: poolRead(.studio, shared),
        ])
        let (store, reader) = store(everywhere)
        await store.refreshForAction()
        #expect(store.state.sharedAccounts.map(\.pools) == [Pool.allCases])

        // O Work fica sem acesso e o Studio deixa de responder: este
        // continua a mostrar as suas contas, e por isso continua na marca.
        reader.answer(
            with: refreshOf([.personal: poolRead(.personal, shared), .work: .noAccess(.managementAPIOff)]))
        await store.refreshForAction()
        #expect(store.state.pools[.studio]?.lastReading?.accounts.count == 1)
        #expect(store.state.sharedAccounts.map(\.pools) == [[.personal, .studio]])
        let account = store.state.pools[.personal]!.lastReading!.accounts[0]
        #expect(store.state.pools(sharing: account) == [.personal, .studio])

        // Só com o Personal a mostrar contas já não há conta partilhada.
        reader.answer(
            with: refreshOf([
                .personal: poolRead(.personal, shared), .work: .noAccess(.managementAPIOff),
                .studio: .noAccess(.keyRejected),
            ]))
        await store.refreshForAction()
        #expect(store.state.sharedAccounts.isEmpty)

        reader.answer(with: everywhere)
        await store.refreshForAction()
        #expect(store.state.sharedAccounts.map(\.pools) == [Pool.allCases])
    }

    @Test("Um pool nunca lido que deixou de responder não entra nas contas partilhadas")
    func neverReadUnreachablePoolIsNotShared() async {
        let shared = accountJSON(name: "codex-eva@example.com", provider: "codex", email: "eva@example.com")
        let (store, _) = store(refreshOf([.personal: poolRead(.personal, shared), .work: poolRead(.work, shared)]))

        await store.refreshForAction()

        #expect(store.state.pools[.studio]?.status == .unreachable)
        #expect(store.state.sharedAccounts.map(\.pools) == [[.personal, .work]])
    }

    @Test("Passar por sem acesso não apaga a última leitura: se o pool deixar de responder, ela volta com a sua hora")
    func lastReadingSurvivesNoAccess() async {
        let personal = poolRead(.personal, accountJSON())
        let work = poolRead(.work, accountJSON(name: "claude-rui@example.com", email: "rui@example.com"))
        let (store, reader) = store(refreshOf([.personal: personal, .work: work]))
        await store.refreshForAction()
        let lastReading = store.state.pools[.work]?.lastReading

        clock.advance(by: 120)
        reader.answer(with: refreshOf([.personal: personal, .work: .noAccess(.keyRejected)]))
        await store.refreshForAction()
        // Sem acesso, o pool não mostra contas.
        #expect(
            store.state.pools[.work] == PoolState(status: .noAccess(.keyRejected), lastReading: nil, lastReadAt: nil))

        clock.advance(by: 120)
        reader.answer(with: refreshOf([.personal: personal]))
        await store.refreshForAction()
        #expect(lastReading != nil)
        #expect(
            store.state.pools[.work]
                == PoolState(status: .unreachable, lastReading: lastReading, lastReadAt: listingNow))
    }

    @Test("Uma conta que só está num pool não é partilhada")
    func accountInOnePoolIsNotShared() async {
        let (store, _) = store(threePoolsRead())

        await store.refreshForAction()

        #expect(store.state.sharedAccounts.isEmpty)
        #expect(store.state.pools(sharing: store.state.pools[.work]!.lastReading!.accounts[0]).isEmpty)
    }
}
