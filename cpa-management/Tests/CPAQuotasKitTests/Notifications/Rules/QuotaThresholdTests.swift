import Foundation
import Testing

@testable import CPAQuotasKit

@Suite("Avisos: o limiar de quota")
struct QuotaThresholdTests {
    @Test("Avisa na primeira medição atual que cruza os 20%")
    func crossesAttention() {
        var run = SituationRun()

        #expect(run.refresh(workConsulted(quotaAccount(62, at: run.now))).send.isEmpty)
        let outcome = run.refresh(workConsulted(quotaAccount(18, at: run.now)))

        #expect(outcome.thresholds == [.attention])
        #expect(outcome.namedPools == [[.work]])
        #expect(outcome.withdraw.isEmpty)
    }

    @Test("Os limiares são os das janelas: 20% ainda avisa, 21% não")
    func boundaries() {
        var above = SituationRun()
        #expect(above.refresh(workConsulted(quotaAccount(21, at: above.now))).send.isEmpty)

        var at = SituationRun()
        #expect(at.refresh(workConsulted(quotaAccount(20, at: at.now))).thresholds == [.attention])

        var critical = SituationRun()
        #expect(critical.refresh(workConsulted(quotaAccount(5, at: critical.now))).thresholds == [.critical])
    }

    @Test("Só uma medição atual avisa: uma antiga não")
    func oldReadingDoesNotNotify() {
        var run = SituationRun()

        let old = run.refresh(workConsulted(quotaAccount(3, at: run.now, observedAgo: 25 * hour)))
        #expect(old.send.isEmpty)

        // A medição atual que vier depois ainda avisa.
        let current = run.refresh(workConsulted(quotaAccount(3, at: run.now)))
        #expect(current.thresholds == [.critical])
    }

    @Test("Uma janela reposta sem leitura não avisa")
    func resetWithoutReadingDoesNotNotify() {
        var run = SituationRun()
        let passed = run.now.addingTimeInterval(-hour)

        #expect(run.refresh(workConsulted(quotaAccount(3, at: run.now, observedAgo: 2 * hour, reset: passed))).send.isEmpty)
    }

    @Test("Se a primeira medição já for crítica, sai só o aviso de 5%")
    func firstReadingCritical() {
        var run = SituationRun()

        #expect(run.refresh(workConsulted(quotaAccount(4, at: run.now))).thresholds == [.critical])
    }

    @Test("O aviso de 5% substitui o de 20% da mesma conta e janela")
    func criticalReplacesAttention() {
        var run = SituationRun()

        let attention = run.refresh(workConsulted(quotaAccount(18, at: run.now)))
        let critical = run.refresh(workConsulted(quotaAccount(4, at: run.now)))

        #expect(critical.thresholds == [.critical])
        // O mesmo identificador: quem entrega troca o aviso de 20% pelo de 5%.
        #expect(critical.send.map(\.id) == attention.send.map(\.id))
        #expect(critical.withdraw.isEmpty)
    }

    @Test("Há um só aviso por conta, janela e limiar em cada período")
    func oncePerPeriod() {
        var run = SituationRun()

        #expect(run.refresh(workConsulted(quotaAccount(18, at: run.now))).thresholds == [.attention])
        #expect(run.refresh(workConsulted(quotaAccount(17, at: run.now))).send.isEmpty)
        #expect(run.refresh(workConsulted(quotaAccount(4, at: run.now))).thresholds == [.critical])
        #expect(run.refresh(workConsulted(quotaAccount(3, at: run.now))).send.isEmpty)
        // Subir e voltar a descer no mesmo período não repete nenhum dos dois.
        #expect(run.refresh(workConsulted(quotaAccount(40, at: run.now))).send.isEmpty)
        #expect(run.refresh(workConsulted(quotaAccount(18, at: run.now))).send.isEmpty)
        #expect(run.refresh(workConsulted(quotaAccount(4, at: run.now))).send.isEmpty)
    }

    @Test(
        "Numa medição feita depois da reposição avisada, 119 segundos de diferença são o mesmo período e 120 um novo, como no aviso do Pushover",
        arguments: [(119.0, [QuotaThreshold]()), (120.0, [QuotaThreshold.attention])])
    func resetBoundary(moved: TimeInterval, expected: [QuotaThreshold]) {
        var run = SituationRun()
        let reset = queryNow.addingTimeInterval(10 * minute)
        #expect(run.refresh(workConsulted(quotaAccount(18, at: run.now, reset: reset))).thresholds == [.attention])

        // Um minuto depois da reposição avisada, com uma medição de há 30 segundos.
        let now = reset.addingTimeInterval(minute)
        let next = run.refresh(
            workConsulted(quotaAccount(18, at: now, observedAgo: 30, reset: reset.addingTimeInterval(moved))),
            after: now.timeIntervalSince(run.now))

        #expect(next.thresholds == expected)
    }

    @Test("Uma reposição que muda mais de 120 segundos, numa medição feita depois da anterior, é um período novo")
    func newPeriod() {
        var run = SituationRun()
        let reset = queryNow.addingTimeInterval(hour)

        #expect(run.refresh(workConsulted(quotaAccount(4, at: run.now, reset: reset))).thresholds == [.critical])
        // Duas horas depois a janela já recomeçou: a medição é posterior à reposição avisada.
        let next = run.refresh(
            workConsulted(quotaAccount(18, at: run.now.addingTimeInterval(2 * hour), reset: reset.addingTimeInterval(5 * hour))),
            after: 2 * hour)

        #expect(next.thresholds == [.attention])
    }

    @Test("Uma reposição que salta a meio do período e volta não repete o aviso, como no aviso do Pushover")
    func resetJumpsMidPeriod() {
        var run = SituationRun()
        let reset = queryNow.addingTimeInterval(3 * day)

        // As três medições são anteriores à reposição avisada: é o mesmo período.
        let first = run.refresh(workConsulted(quotaAccount(18, at: run.now, reset: reset)))
        let jumped = run.refresh(workConsulted(quotaAccount(18, at: run.now, reset: reset.addingTimeInterval(10 * minute))))
        let back = run.refresh(workConsulted(quotaAccount(18, at: run.now, reset: reset)))

        #expect(first.thresholds == [.attention])
        #expect(jumped.send.isEmpty && jumped.withdraw.isEmpty)
        #expect(back.send.isEmpty && back.withdraw.isEmpty)
        // O limiar seguinte ainda avisa, com a reposição deslocada.
        let critical = run.refresh(workConsulted(quotaAccount(4, at: run.now, reset: reset.addingTimeInterval(10 * minute))))
        #expect(critical.thresholds == [.critical])
    }

    @Test("A situação esquece-se 24 horas depois da reposição, e o aviso sai com ela")
    func forgottenAfterReset() {
        var run = SituationRun()
        let reset = queryNow.addingTimeInterval(hour)

        let sent = run.refresh(workConsulted(quotaAccount(18, at: run.now, reset: reset)))
        let before = run.refresh(workConsulted(account()), after: 24 * hour)
        let after = run.refresh(workConsulted(account()), after: hour)

        #expect(before.withdraw.isEmpty)
        #expect(after.withdraw == sent.send.map(\.id))
        #expect(run.memory?.entries.isEmpty == true)
    }

    @Test("Às 24 horas exatas depois da reposição a situação ainda fica; um segundo depois esquece-se, como no aviso do Pushover")
    func forgetBoundary() {
        var run = SituationRun()
        let reset = queryNow.addingTimeInterval(hour)
        let sent = run.refresh(workConsulted(quotaAccount(18, at: run.now, reset: reset)))
        let dayAfter = reset.addingTimeInterval(24 * hour)

        let exact = run.refresh(workConsulted(account()), after: dayAfter.timeIntervalSince(run.now))
        let later = run.refresh(workConsulted(account()), after: dayAfter.addingTimeInterval(1).timeIntervalSince(run.now))

        #expect(exact.withdraw.isEmpty)
        #expect(later.withdraw == sent.send.map(\.id))
    }

    @Test("Cada janela da conta avisa por si")
    func eachWindow() {
        var run = SituationRun()
        let both = account(windows: [
            window("5h", duration: 5 * hour, remaining: 4, observedAgo: minute, resetIn: 2 * hour),
            window("7d", remaining: 18, observedAgo: minute),
        ])

        let outcome = run.refresh(workConsulted(both))

        #expect(outcome.thresholds == [.critical, .attention])
        #expect(Set(outcome.send.map(\.id)).count == 2)
    }

    @Test("Os avisos seguem a conta e a janela, não o nível do pool")
    func notThePoolLevel() {
        var run = SituationRun()
        // O total do pool está bem: 4% + 90% + 90% de 300%.
        let low = quotaAccount(4, at: run.now, address: "a…@example.com")
        let fine = quotaAccount(90, at: run.now, address: "b…@example.com")
        let alsoFine = quotaAccount(90, at: run.now, address: "c…@example.com")
        let listing = PoolListing(pool: .work, version: nil, accounts: [low, fine, alsoFine], unreadableAccountCount: 0)
        let state = RefreshState(
            pools: [.work: PoolState(status: .read, lastReading: listing, lastReadAt: run.now)],
            lastRefreshAt: run.now
        )
        #expect(state.levels(at: run.now)[.work] == .normal)

        let outcome = run.refresh(workConsulted(low, fine, alsoFine))

        #expect(outcome.thresholds == [.critical])
    }

    @Test("Um pool que respondeu em parte não confirma o limiar: avisa quando for lido por inteiro")
    func partialPoolDoesNotConfirm() {
        var run = SituationRun()
        let partial = PoolListing(
            pool: .work, version: nil, accounts: [quotaAccount(4, at: run.now)], unreadableAccountCount: 1)

        #expect(run.refresh(consulted([.work: .partial(partial)])).send.isEmpty)
        #expect(run.refresh(workConsulted(quotaAccount(4, at: run.now))).thresholds == [.critical])
    }

    @Test("Um pool que deixa de se ler não esquece nem retira o limiar avisado")
    func unreadPoolDoesNotEnd() {
        var run = SituationRun()
        run.refresh(workConsulted(quotaAccount(18, at: run.now)))

        for unread in [PoolRead.unreachable(.timedOut), .noAccess(.keyRejected), .partial(listing(.work, unreadable: 1))] {
            let outcome = run.refresh(consulted([.work: unread]))
            #expect(outcome.withdraw.isEmpty)
        }
        #expect(run.refresh(workConsulted(quotaAccount(18, at: run.now))).send.isEmpty)
    }

    @Test("Uma consulta falhada não avisa nem esquece nada")
    func failedRefreshChangesNothing() {
        var run = SituationRun()
        let reset = queryNow.addingTimeInterval(hour)
        run.refresh(workConsulted(quotaAccount(18, at: run.now, reset: reset)))
        let memory = run.memory

        let outcome = run.refresh(noPoolAnswered, after: 30 * hour)

        #expect(outcome.send.isEmpty)
        #expect(outcome.withdraw.isEmpty)
        #expect(outcome.memory == memory)
    }
}
