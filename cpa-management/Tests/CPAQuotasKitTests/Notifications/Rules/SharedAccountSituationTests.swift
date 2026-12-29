import Foundation
import Testing

@testable import CPAQuotasKit

/// A conta partilhada: o mesmo provider e o mesmo `name` em cada pool dado.
private let sharedAddress = "c…@example.com"

/// Uma consulta em que a conta partilhada está nestes pools com a quota dada.
/// Os outros pools foram lidos, sem contas.
private func sharedQuota(_ remaining: Double, in pools: [Pool], at now: Date, others: [Pool: PoolRead] = [:]) -> Refresh {
    var reads = others
    for pool in pools {
        reads[pool] = .read(listing(pool, quotaAccount(remaining, at: now, address: sharedAddress, pool: pool)))
    }
    return consulted(reads)
}

/// Uma consulta em que a conta partilhada está nestes pools com o estado dado.
private func sharedState(_ states: [Pool: AccountState]) -> Refresh {
    var reads: [Pool: PoolRead] = [:]
    for (pool, state) in states {
        reads[pool] = .read(listing(pool, account(sharedAddress, pool: pool, provider: .codex, state: state)))
    }
    return consulted(reads)
}

@Suite("Avisos: a conta partilhada")
struct SharedAccountSituationTests {
    @Test("A quota de uma conta partilhada dá um só aviso, que nomeia os pools")
    func oneQuotaNotice() {
        var run = SituationRun()

        let outcome = run.refresh(sharedQuota(18, in: [.work, .personal, .studio], at: run.now))
        let next = run.refresh(sharedQuota(17, in: [.work, .personal, .studio], at: run.now))

        #expect(outcome.thresholds == [.attention])
        #expect(outcome.namedPools == [[.personal, .work, .studio]])
        #expect(next.send.isEmpty)
    }

    @Test("A conta partilhada leva a medição mais recente de todos os pools")
    func latestReadingOfAllPools() {
        var run = SituationRun()
        let stale = quotaAccount(50, at: run.now, address: sharedAddress, pool: .personal, observedAgo: hour)
        let fresh = quotaAccount(4, at: run.now, address: sharedAddress, pool: .work)

        let outcome = run.refresh(consulted([.personal: .read(listing(.personal, stale)), .work: .read(listing(.work, fresh))]))

        #expect(outcome.thresholds == [.critical])
        #expect(outcome.namedPools == [[.personal, .work]])
    }

    @Test("Outro pool que entre mais tarde na mesma situação de quota dá um aviso novo")
    func anotherPoolLater() {
        var run = SituationRun()

        let first = run.refresh(sharedQuota(18, in: [.personal, .work], at: run.now))
        let joined = run.refresh(sharedQuota(18, in: [.personal, .work, .studio], at: run.now))
        let after = run.refresh(sharedQuota(18, in: [.personal, .work, .studio], at: run.now))

        #expect(joined.thresholds == [.attention])
        #expect(joined.namedPools == [[.personal, .work, .studio]])
        // O aviso novo troca o anterior: fica um só por conta e janela.
        #expect(joined.send.map(\.id) == first.send.map(\.id))
        #expect(joined.withdraw.isEmpty)
        #expect(after.send.isEmpty)
    }

    @Test("Um pool que deixa de se ler não repete o aviso de quota da conta partilhada")
    func unreadPoolDoesNotRepeat() {
        var run = SituationRun()
        run.refresh(sharedQuota(18, in: [.personal, .work], at: run.now))

        for unread in [PoolRead.unreachable(.timedOut), .noAccess(.keyRejected)] {
            let without = run.refresh(sharedQuota(18, in: [.work], at: run.now, others: [.personal: unread]))
            let back = run.refresh(sharedQuota(18, in: [.personal, .work], at: run.now))

            #expect(without.thresholds.isEmpty)
            #expect(back.thresholds.isEmpty)
        }
    }

    @Test("O aviso de 5% que sai com um pool por ler retira o de 20%, e não se repete quando esse pool volta")
    func criticalWhileAPoolIsUnread() {
        var run = SituationRun()
        let attention = run.refresh(sharedQuota(18, in: [.personal, .work], at: run.now))

        // O Personal deixou de responder: o aviso de 5% leva o identificador do Work.
        let critical = run.refresh(
            sharedQuota(4, in: [.work], at: run.now, others: [.personal: .unreachable(.timedOut)]))
        let back = run.refresh(sharedQuota(4, in: [.personal, .work], at: run.now))
        let after = run.refresh(sharedQuota(4, in: [.personal, .work], at: run.now))

        #expect(critical.thresholds == [.critical])
        #expect(critical.send.map(\.id) != attention.send.map(\.id))
        // O aviso de 20%, que levava o identificador do Personal, sai logo.
        #expect(critical.withdraw == attention.send.map(\.id))
        // Quando o Personal volta não há aviso novo.
        #expect(back.send.isEmpty && back.withdraw.isEmpty)
        #expect(after.send.isEmpty && after.withdraw.isEmpty)
    }

    @Test("Com o pool do aviso por ler, o aviso novo de outro pool troca o anterior")
    func joinedWhileTheHolderIsUnread() {
        var run = SituationRun()
        let first = run.refresh(sharedQuota(18, in: [.personal, .work], at: run.now))

        // O Personal deixa de responder e a conta entra no Studio.
        let joined = run.refresh(
            sharedQuota(18, in: [.work, .studio], at: run.now, others: [.personal: .unreachable(.timedOut)]))
        let back = run.refresh(sharedQuota(18, in: [.personal, .work, .studio], at: run.now))

        #expect(joined.thresholds == [.attention])
        #expect(joined.namedPools == [[.work, .studio]])
        // Fica um só aviso por conta e janela: o anterior, do Personal, sai logo.
        #expect(joined.withdraw == first.send.map(\.id))
        #expect(first.send.map(\.id) != joined.send.map(\.id))
        // Quando o Personal volta não há aviso novo nem nada a retirar.
        #expect(back.send.isEmpty && back.withdraw.isEmpty)
    }

    @Test("Quando a conta sai do pool que deu o identificador, o aviso de 5% ainda retira o de 20%")
    func holderLeftThePool() {
        var run = SituationRun()
        let attention = run.refresh(sharedQuota(18, in: [.personal, .work], at: run.now))

        // A conta saiu do Personal, que foi lido por inteiro.
        let left = run.refresh(sharedQuota(18, in: [.work], at: run.now))
        let critical = run.refresh(sharedQuota(4, in: [.work], at: run.now))

        #expect(left.send.isEmpty && left.withdraw.isEmpty)
        #expect(critical.thresholds == [.critical])
        #expect(critical.withdraw == attention.send.map(\.id))
    }

    @Test("O limiar já avisado num pool não desce quando outro pool entra")
    func notifiedThresholdNeverGoesDown() {
        var run = SituationRun()
        #expect(run.refresh(sharedQuota(4, in: [.work], at: run.now)).thresholds == [.critical])

        // A quota sobe aos 18% e a conta entra no Personal: um aviso novo, de 20%.
        let joined = run.refresh(sharedQuota(18, in: [.personal, .work], at: run.now))
        let down = run.refresh(sharedQuota(4, in: [.personal, .work], at: run.now))

        #expect(joined.thresholds == [.attention])
        // O de 5% já saiu neste período: não se repete, e o aviso entregue fica.
        #expect(down.send.isEmpty)
        #expect(down.withdraw.isEmpty)
    }

    @Test("A conta partilhada a reautenticar em vários pools dá um só aviso, que os nomeia")
    func oneReauthenticationNotice() {
        var run = SituationRun()
        let expired = sharedState([.personal: .tokenExpired, .work: .needsReauthentication, .studio: .active])

        run.refresh(expired)
        let outcome = run.refresh(expired)

        #expect(outcome.send.count == 1)
        #expect(outcome.namedPools == [[.personal, .work]])
    }

    @Test("Outro pool que entre mais tarde na mesma situação dá um aviso novo, só seu")
    func anotherPoolReauthenticatesLater() {
        var run = SituationRun()
        let one = sharedState([.personal: .tokenExpired, .work: .active])
        let two = sharedState([.personal: .tokenExpired, .work: .tokenExpired])
        run.refresh(one)
        let first = run.refresh(one)

        run.refresh(two)
        let second = run.refresh(two)

        #expect(first.namedPools == [[.personal]])
        #expect(second.namedPools == [[.work]])
        #expect(second.send.map(\.id) != first.send.map(\.id))
        #expect(second.withdraw.isEmpty)
    }

    @Test("O aviso que nomeia dois pools só sai quando a situação acaba no último, pela ordem dos pools")
    func sharedNoticeOutlivesItsFirstPool() {
        var run = SituationRun()
        let two = sharedState([.personal: .tokenExpired, .work: .tokenExpired])
        run.refresh(two)
        let sent = run.refresh(two)

        // Acaba no Personal, que deu o identificador ao aviso: o Work ainda pede o gesto.
        let personalEnded = run.refresh(sharedState([.personal: .active, .work: .tokenExpired]))
        let still = run.refresh(sharedState([.personal: .active, .work: .tokenExpired]))
        let workEnded = run.refresh(sharedState([.personal: .active, .work: .active]))

        #expect(sent.send.count == 1)
        #expect(personalEnded.withdraw.isEmpty && still.withdraw.isEmpty)
        #expect(personalEnded.send.isEmpty && still.send.isEmpty)
        #expect(workEnded.withdraw == sent.send.map(\.id))
        #expect(run.memory?.entries.isEmpty == true)
    }

    @Test("O aviso que nomeia dois pools só sai quando a situação acaba no último, pela ordem inversa")
    func sharedNoticeOutlivesItsSecondPool() {
        var run = SituationRun()
        let two = sharedState([.personal: .tokenExpired, .work: .tokenExpired])
        run.refresh(two)
        let sent = run.refresh(two)

        let workEnded = run.refresh(sharedState([.personal: .tokenExpired, .work: .active]))
        let personalEnded = run.refresh(sharedState([.personal: .active, .work: .active]))

        #expect(workEnded.withdraw.isEmpty)
        #expect(personalEnded.withdraw == sent.send.map(\.id))
        #expect(run.memory?.entries.isEmpty == true)
    }

    @Test("O aviso de dois pools sai de uma vez quando a situação acaba nos dois, ou a conta sai deles")
    func sharedNoticeEndsInBothAtOnce() {
        for over in [sharedState([.personal: .active, .work: .active]), consulted()] {
            var run = SituationRun()
            let two = sharedState([.personal: .tokenExpired, .work: .tokenExpired])
            run.refresh(two)
            let sent = run.refresh(two)

            #expect(run.refresh(over).withdraw == sent.send.map(\.id))
            #expect(run.memory?.entries.isEmpty == true)
        }
    }

    @Test("Enquanto o aviso de dois pools está entregue, o pool que volta à situação não avisa outra vez")
    func keptNoticeCoversItsPoolAgain() {
        var run = SituationRun()
        let two = sharedState([.personal: .tokenExpired, .work: .tokenExpired])
        run.refresh(two)
        let sent = run.refresh(two)
        run.refresh(sharedState([.personal: .active, .work: .tokenExpired]))

        // O Personal volta a precisar de reautenticar: o aviso entregue já o diz.
        #expect(run.refresh(two).send.isEmpty)
        #expect(run.refresh(two).send.isEmpty)
        // Acaba no Work e depois no Personal: o aviso sai uma vez, no fim.
        #expect(run.refresh(sharedState([.personal: .tokenExpired, .work: .active])).withdraw.isEmpty)
        #expect(run.refresh(sharedState([.personal: .active, .work: .active])).withdraw == sent.send.map(\.id))
    }

    @Test("Cada aviso sai com as situações que nomeia: o pool que entrou mais tarde tem o seu")
    func eachNoticeEndsWithItsOwnPools() {
        var run = SituationRun()
        let two = sharedState([.personal: .tokenExpired, .work: .tokenExpired])
        run.refresh(one(in: .personal))
        let personal = run.refresh(one(in: .personal))
        run.refresh(two)
        let work = run.refresh(two)

        let personalEnded = run.refresh(sharedState([.personal: .active, .work: .tokenExpired]))
        let workEnded = run.refresh(sharedState([.personal: .active, .work: .active]))

        #expect(personalEnded.withdraw == personal.send.map(\.id))
        #expect(workEnded.withdraw == work.send.map(\.id))
    }

    @Test("O aviso de pausa que nomeia dois pools só sai quando a pausa acaba no último")
    func sharedPauseNoticeOutlivesItsFirstPool() {
        var run = SituationRun()
        let pause = ModelPause(model: "gpt-codex", until: queryNow.addingTimeInterval(6 * hour), httpStatus: 429)
        func pools(_ paused: [Pool]) -> Refresh {
            var reads: [Pool: PoolRead] = [:]
            for pool in [Pool.work, .studio] {
                let pauses = paused.contains(pool) ? [pause] : []
                reads[pool] = .read(listing(pool, account(sharedAddress, pool: pool, provider: .codex, pauses: pauses)))
            }
            return consulted(reads)
        }
        run.refresh(pools([.work, .studio]))
        let sent = run.refresh(pools([.work, .studio]))

        let workEnded = run.refresh(pools([.studio]))
        // A pausa volta ao Work antes da hora anunciada: não avisa outra vez.
        let workAgain = run.refresh(pools([.work, .studio]))
        let bothEnded = run.refresh(pools([]))

        #expect(workEnded.withdraw.isEmpty)
        #expect(workAgain.send.isEmpty && run.refresh(pools([.work, .studio])).send.isEmpty)
        #expect(bothEnded.withdraw == sent.send.map(\.id))
    }

    @Test("A pausa que volta ao pool que não deu o identificador continua nomeada no aviso entregue")
    func pauseReturnsInTheNamedPool() {
        var run = SituationRun()
        let pause = ModelPause(model: "gpt-codex", until: queryNow.addingTimeInterval(6 * hour), httpStatus: 429)
        func pools(_ paused: [Pool]) -> Refresh {
            var reads: [Pool: PoolRead] = [:]
            for pool in [Pool.work, .studio] {
                let pauses = paused.contains(pool) ? [pause] : []
                reads[pool] = .read(listing(pool, account(sharedAddress, pool: pool, provider: .codex, pauses: pauses)))
            }
            return consulted(reads)
        }
        run.refresh(pools([.work, .studio]))
        let sent = run.refresh(pools([.work, .studio]))

        // Some do Studio e volta, com o aviso do Work ainda entregue.
        run.refresh(pools([.work]))
        let back = run.refresh(pools([.work, .studio]))
        // Acaba no Work: o aviso ainda nomeia o Studio, onde a pausa continua.
        let workEnded = run.refresh(pools([.studio]))
        let bothEnded = run.refresh(pools([]))

        #expect(back.send.isEmpty && back.withdraw.isEmpty)
        #expect(workEnded.withdraw.isEmpty)
        #expect(bothEnded.withdraw == sent.send.map(\.id))
    }

    private func one(in pool: Pool) -> Refresh {
        sharedState([pool: .tokenExpired])
    }

    @Test("A pausa de uma conta partilhada em vários pools dá um só aviso, que os nomeia")
    func onePauseNotice() {
        var run = SituationRun()
        let pause = ModelPause(model: "gpt-codex", until: queryNow.addingTimeInterval(hour), httpStatus: 429)
        let refresh = consulted(
            Dictionary(
                uniqueKeysWithValues: [Pool.work, .studio].map { pool in
                    (pool, PoolRead.read(listing(pool, account(sharedAddress, pool: pool, provider: .codex, pauses: [pause]))))
                }))

        run.refresh(refresh)
        let outcome = run.refresh(refresh)

        #expect(outcome.send.count == 1)
        #expect(outcome.namedPools == [[.work, .studio]])
    }

    @Test("Duas contas com o mesmo endereço e outro `name` não são a mesma conta")
    func sameAddressIsNotShared() {
        var run = SituationRun()
        let personal = quotaAccount(18, at: run.now, address: sharedAddress, pool: .personal)
        let work = account(
            sharedAddress, pool: .work, name: "claude-other-identity",
            windows: [window("7d", remaining: 18, observedAgo: minute, now: run.now)])

        let outcome = run.refresh(consulted([.personal: .read(listing(.personal, personal)), .work: .read(listing(.work, work))]))

        #expect(outcome.namedPools == [[.personal], [.work]])
    }
}
