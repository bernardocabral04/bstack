import Foundation
import Testing

@testable import CPAQuotasKit

// O aviso de uma conta partilhada sai quando acaba a última situação que ele
// nomeia: nem antes, nem depois. Cada situação nomeada sabe que aviso a nomeia.

private let address = "c…@example.com"

/// Uma consulta em que a conta partilhada precisa de reautenticar nestes pools e
/// serve nos outros. Um pool em `absent` foi lido sem a conta; um em `unread`
/// ficou sem acesso, que não dá aviso.
private func expired(_ pools: [Pool], absent: [Pool] = [], unread: [Pool] = []) -> Refresh {
    var reads: [Pool: PoolRead] = [:]
    for pool in Pool.allCases {
        if unread.contains(pool) {
            reads[pool] = .noAccess(.keyRejected)
        } else if absent.contains(pool) {
            reads[pool] = .read(listing(pool))
        } else {
            let state: AccountState = pools.contains(pool) ? .tokenExpired : .active
            reads[pool] = .read(listing(pool, account(address, pool: pool, provider: .codex, state: state)))
        }
    }
    return consulted(reads)
}

/// Uma consulta em que a conta partilhada tem a pausa do modelo nestes pools.
private func paused(_ pools: [Pool], until: Date = queryNow.addingTimeInterval(6 * hour)) -> Refresh {
    var reads: [Pool: PoolRead] = [:]
    for pool in Pool.allCases {
        let pauses = pools.contains(pool) ? [ModelPause(model: "gpt-codex", until: until, httpStatus: 429)] : []
        reads[pool] = .read(listing(pool, account(address, pool: pool, provider: .codex, pauses: pauses)))
    }
    return consulted(reads)
}

/// Os avisos que ficam entregues ao longo de uma sequência de consultas.
private struct Delivered {
    var run = SituationRun()
    var ids: Set<SituationHash> = []

    @discardableResult
    mutating func refresh(_ refresh: Refresh, after wait: TimeInterval = 0) -> SituationRules.Outcome {
        let outcome = run.refresh(refresh, after: wait)
        ids.subtract(outcome.withdraw)
        ids.formUnion(outcome.send.map(\.id))
        return outcome
    }
}

@Suite("Avisos: o aviso da conta partilhada sai com a última situação que nomeia")
struct SharedNoticeTests {
    @Test("O aviso próprio de um pool que entrou mais tarde sai quando acaba nesse pool")
    func laterPoolEndsItsOwnNotice() {
        var delivered = Delivered()
        delivered.refresh(expired([.personal, .work]))
        let together = delivered.refresh(expired([.personal, .work]))
        delivered.refresh(expired([.personal, .work, .studio]))
        let later = delivered.refresh(expired([.personal, .work, .studio]))

        // Acaba no Studio: o seu aviso sai, e o dos outros dois fica.
        let ended = delivered.refresh(expired([.personal, .work]))

        #expect(later.namedPools == [[.studio]])
        #expect(ended.withdraw == later.send.map(\.id))
        #expect(delivered.ids == Set(together.send.map(\.id)))
    }

    @Test("A pausa que volta a um pool cujo aviso já saiu não prende o aviso de outro pool")
    func returningPauseDoesNotJoinAnotherNotice() {
        var delivered = Delivered()
        delivered.refresh(paused([.personal]))
        let personal = delivered.refresh(paused([.personal]))
        delivered.refresh(paused([.personal, .work]))
        let work = delivered.refresh(paused([.personal, .work]))

        // Deixa o Work, e o aviso do Work sai; volta antes da hora anunciada, sem aviso.
        let left = delivered.refresh(paused([.personal]))
        let back = delivered.refresh(paused([.personal, .work]))
        // Acaba no Personal: o aviso do Personal só nomeava o Personal.
        let ended = delivered.refresh(paused([.work]))

        #expect(left.withdraw == work.send.map(\.id))
        #expect(back.send.isEmpty && back.withdraw.isEmpty)
        #expect(ended.withdraw == personal.send.map(\.id))
        #expect(delivered.ids.isEmpty)
    }

    @Test(
        "Com os três pools num só aviso, ele sai quando acaba no último, por qualquer ordem",
        arguments: [
            [Pool.personal, .work, .studio], [.personal, .studio, .work],
            [.work, .personal, .studio], [.work, .studio, .personal],
            [.studio, .personal, .work], [.studio, .work, .personal],
        ])
    func threePoolsAnyOrder(order: [Pool]) {
        var delivered = Delivered()
        delivered.refresh(expired(Pool.allCases))
        let sent = delivered.refresh(expired(Pool.allCases))
        #expect(sent.namedPools == [Pool.allCases])

        var remaining = Pool.allCases
        for pool in order.dropLast() {
            remaining.removeAll { $0 == pool }
            let outcome = delivered.refresh(expired(remaining))
            #expect(outcome.send.isEmpty && outcome.withdraw.isEmpty)
        }
        let last = delivered.refresh(expired([]))

        #expect(last.withdraw == sent.send.map(\.id))
        #expect(delivered.run.memory?.entries.isEmpty == true)
    }

    @Test(
        "Com um aviso de dois pools e um aviso próprio do terceiro, cada um sai com as suas situações",
        arguments: [
            [Pool.personal, .work, .studio], [.personal, .studio, .work],
            [.work, .personal, .studio], [.work, .studio, .personal],
            [.studio, .personal, .work], [.studio, .work, .personal],
        ])
    func twoNoticesAnyOrder(order: [Pool]) {
        var delivered = Delivered()
        delivered.refresh(expired([.personal, .work]))
        let pair = delivered.refresh(expired([.personal, .work]))
        delivered.refresh(expired(Pool.allCases))
        let single = delivered.refresh(expired(Pool.allCases))

        var remaining = Pool.allCases
        for pool in order {
            remaining.removeAll { $0 == pool }
            delivered.refresh(expired(remaining))
            // O aviso dos dois fica enquanto um deles continuar; o do terceiro, enquanto ele continuar.
            var expected: Set<SituationHash> = []
            if remaining.contains(.personal) || remaining.contains(.work) { expected.formUnion(pair.send.map(\.id)) }
            if remaining.contains(.studio) { expected.formUnion(single.send.map(\.id)) }
            #expect(delivered.ids == expected)
        }
        #expect(delivered.run.memory?.entries.isEmpty == true)
    }

    @Test("Com o pool nomeado por ler, o aviso fica; sai quando esse pool mostra que acabou")
    func namedPoolUnread() {
        var delivered = Delivered()
        delivered.refresh(expired([.personal, .work]))
        let sent = delivered.refresh(expired([.personal, .work]))

        let unread = delivered.refresh(expired([], unread: [.work]))
        let stillUnread = delivered.refresh(expired([], unread: [.work]))
        let read = delivered.refresh(expired([]))

        #expect(unread.withdraw.isEmpty && stillUnread.withdraw.isEmpty)
        #expect(read.withdraw == sent.send.map(\.id))
    }

    @Test("Com o pool que deu o identificador por ler, acabar no outro não retira o aviso")
    func holderPoolUnread() {
        var delivered = Delivered()
        delivered.refresh(expired([.personal, .work]))
        let sent = delivered.refresh(expired([.personal, .work]))

        let unread = delivered.refresh(expired([], unread: [.personal]))
        let read = delivered.refresh(expired([]))

        #expect(unread.withdraw.isEmpty)
        #expect(read.withdraw == sent.send.map(\.id))
    }

    @Test("A conta que sai de um pool acaba aí a situação; o aviso sai quando sair do último", arguments: [Pool.personal, .work])
    func accountLeavesOnePool(first: Pool) {
        var delivered = Delivered()
        delivered.refresh(expired([.personal, .work]))
        let sent = delivered.refresh(expired([.personal, .work]))
        let other: Pool = first == .personal ? .work : .personal

        let left = delivered.refresh(expired([other], absent: [first]))
        let leftBoth = delivered.refresh(expired([], absent: [.personal, .work]))

        #expect(left.withdraw.isEmpty)
        #expect(leftBoth.withdraw == sent.send.map(\.id))
        #expect(delivered.run.memory?.entries.isEmpty == true)
    }

    @Test("A pausa nomeada que some e volta com o aviso entregue continua nomeada; depois de o aviso sair, não")
    func namedPauseReturns() {
        var delivered = Delivered()
        delivered.refresh(paused([.work, .studio]))
        let sent = delivered.refresh(paused([.work, .studio]))

        // Some do Studio e volta com o aviso entregue: continua nomeada.
        delivered.refresh(paused([.work]))
        delivered.refresh(paused([.work, .studio]))
        #expect(delivered.refresh(paused([.studio])).withdraw.isEmpty)
        // Some outra vez, e agora o aviso sai: já não nomeia nada em curso.
        #expect(delivered.refresh(paused([])).withdraw == sent.send.map(\.id))
        // Volta aos dois antes da hora anunciada: nem aviso novo, nem aviso por retirar.
        for _ in 1...3 {
            let outcome = delivered.refresh(paused([.work, .studio]))
            #expect(outcome.send.isEmpty && outcome.withdraw.isEmpty)
        }
        #expect(delivered.ids.isEmpty)
    }

    @Test("Passada a hora anunciada, um aviso novo de um pool não fica com a pausa antiga do outro")
    func newNoticeDoesNotInheritOldNames() {
        var delivered = Delivered()
        let early = queryNow.addingTimeInterval(hour)
        delivered.refresh(paused([.work, .studio], until: early))
        delivered.refresh(paused([.work, .studio], until: early))
        delivered.refresh(paused([], until: early))

        // Depois da hora anunciada o Work volta a ter a pausa e avisa de novo, sozinho.
        let late = queryNow.addingTimeInterval(8 * hour)
        delivered.refresh(paused([.work], until: late), after: 2 * hour)
        let again = delivered.refresh(paused([.work], until: late))
        // O Studio entra depois: tem o seu próprio aviso.
        delivered.refresh(paused([.work, .studio], until: late))
        let joined = delivered.refresh(paused([.work, .studio], until: late))
        let workEnded = delivered.refresh(paused([.studio], until: late))

        #expect(again.namedPools == [[.work]])
        #expect(joined.namedPools == [[.studio]])
        #expect(workEnded.withdraw == again.send.map(\.id))
        #expect(delivered.ids == Set(joined.send.map(\.id)))
    }

    @Test("A pausa lembrada de um pool não se junta ao aviso novo que outro pool recebe depois da sua hora")
    func rememberedPauseDoesNotJoinANewNotice() {
        var delivered = Delivered()
        // O Work anuncia o fim para daqui a 1 hora; o Studio, para daqui a 6.
        func pausedUntil(_ ends: [Pool: TimeInterval]) -> Refresh {
            var reads: [Pool: PoolRead] = [:]
            for (pool, end) in ends {
                let pause = ModelPause(model: "gpt-codex", until: queryNow.addingTimeInterval(end), httpStatus: 429)
                reads[pool] = .read(listing(pool, account(address, pool: pool, provider: .codex, pauses: [pause])))
            }
            return consulted(reads)
        }
        delivered.refresh(pausedUntil([.work: hour, .studio: 6 * hour]))
        let first = delivered.refresh(pausedUntil([.work: hour, .studio: 6 * hour]))
        #expect(delivered.refresh(pausedUntil([:])).withdraw == first.send.map(\.id))

        // Passada a hora do Work, a pausa volta lá e avisa de novo, só do Work.
        delivered.refresh(pausedUntil([.work: 8 * hour]), after: 2 * hour)
        let second = delivered.refresh(pausedUntil([.work: 8 * hour]))
        // Volta ao Studio antes da hora dele: não avisa, e o aviso novo não o nomeia.
        let back = delivered.refresh(pausedUntil([.work: 8 * hour, .studio: 6 * hour]))
        let workEnded = delivered.refresh(pausedUntil([.studio: 6 * hour]))

        #expect(second.namedPools == [[.work]])
        #expect(back.send.isEmpty && back.withdraw.isEmpty)
        #expect(workEnded.withdraw == second.send.map(\.id))
        #expect(delivered.ids.isEmpty)
    }

    /// Uma consulta em que a conta partilhada tem a pausa nestes pools, cada um
    /// com a sua hora de fim, em segundos a contar da hora dos testes.
    private func pausedUntil(_ ends: [Pool: TimeInterval]) -> Refresh {
        var reads: [Pool: PoolRead] = [:]
        for pool in [Pool.personal, .work] {
            let pauses = ends[pool].map { [ModelPause(model: "gpt-codex", until: queryNow.addingTimeInterval($0), httpStatus: 429)] }
            reads[pool] = .read(listing(pool, account(address, pool: pool, provider: .codex, pauses: pauses ?? [])))
        }
        return consulted(reads)
    }

    @Test("O pool nomeado não volta a avisar antes da hora de fim que o aviso anunciou, a do primeiro pool")
    func namedPoolWaitsForTheAnnouncedEnd() {
        var delivered = Delivered()
        // O Personal dá o identificador e a hora anunciada: daqui a 3 horas. A do Work é daqui a 1.
        delivered.refresh(pausedUntil([.personal: 3 * hour, .work: hour]))
        let sent = delivered.refresh(pausedUntil([.personal: 3 * hour, .work: hour]))
        guard case .modelPause(let announced, _)? = sent.send.first?.kind else {
            Issue.record("Faltou o aviso da pausa")
            return
        }
        #expect(announced.until == queryNow.addingTimeInterval(3 * hour))

        // Aos 80 minutos a pausa deixa o Work; aos 90 volta, até daqui a 5 horas, e fica.
        delivered.refresh(pausedUntil([.personal: 3 * hour]), after: 76 * minute)
        for _ in 1...4 {
            let outcome = delivered.refresh(pausedUntil([.personal: 3 * hour, .work: 5 * hour]), after: 8 * minute)
            #expect(outcome.send.isEmpty)
        }
        #expect(delivered.ids == Set(sent.send.map(\.id)))
    }

    @Test("Com a hora do pool nomeado mais tardia do que a anunciada, vale a mais tardia")
    func namedPoolKeepsItsLaterEnd() {
        var delivered = Delivered()
        // O Personal anuncia daqui a 1 hora; a pausa do Work vai até daqui a 3.
        delivered.refresh(pausedUntil([.personal: hour, .work: 3 * hour]))
        let sent = delivered.refresh(pausedUntil([.personal: hour, .work: 3 * hour]))
        // Acaba nos dois, e o aviso sai.
        #expect(delivered.refresh(pausedUntil([:])).withdraw == sent.send.map(\.id))

        // Às 2 horas volta ao Work: ainda antes da sua hora, não avisa.
        delivered.refresh(pausedUntil([.work: 5 * hour]), after: 2 * hour)
        #expect(delivered.refresh(pausedUntil([.work: 5 * hour])).send.isEmpty)
        // Passada a hora anunciada, o Personal volta a avisar, sozinho.
        delivered.refresh(pausedUntil([.personal: 6 * hour, .work: 5 * hour]))
        let personal = delivered.refresh(pausedUntil([.personal: 6 * hour, .work: 5 * hour]))
        #expect(personal.namedPools == [[.personal]])
        // Passada a sua hora, o Work também.
        delivered.refresh(pausedUntil([.personal: 6 * hour, .work: 5 * hour]), after: hour)
        #expect(delivered.refresh(pausedUntil([.personal: 6 * hour, .work: 5 * hour])).namedPools == [[.work]])
    }

    @Test("Depois de reiniciar, a memória ainda diz que aviso nomeia cada situação")
    func restartKeepsTheNames() {
        var before = SituationRun()
        before.refresh(expired([.personal, .work]))
        let pair = before.refresh(expired([.personal, .work]))
        before.refresh(expired(Pool.allCases))
        let single = before.refresh(expired(Pool.allCases))

        var after = SituationRun(memory: before.memory, now: before.now.addingTimeInterval(hour))
        let studioEnded = after.refresh(expired([.personal, .work]))
        let personalEnded = after.refresh(expired([.work]))
        let workEnded = after.refresh(expired([]))

        #expect(studioEnded.withdraw == single.send.map(\.id))
        #expect(personalEnded.withdraw.isEmpty)
        #expect(workEnded.withdraw == pair.send.map(\.id))
    }
}
