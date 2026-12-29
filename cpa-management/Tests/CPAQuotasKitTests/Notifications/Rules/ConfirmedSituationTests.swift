import Foundation
import Testing

@testable import CPAQuotasKit

/// Uma conta do Work no estado dado.
private func inState(_ state: AccountState) -> Account {
    account("r…@example.org", provider: .codex, state: state)
}

/// Uma conta ativa do Work com uma pausa do modelo até daqui a `ends`.
private func paused(_ model: String = "claude-opus", ends: TimeInterval = 6 * hour, from now: Date = queryNow) -> Account {
    account(
        "m…@example.org",
        pauses: [ModelPause(model: model, until: now.addingTimeInterval(ends), httpStatus: 429)])
}

private func workListing(_ accounts: Account..., unreadable: Int = 0) -> PoolListing {
    PoolListing(pool: .work, version: nil, accounts: accounts, unreadableAccountCount: unreadable)
}

@Suite("Avisos: a conta a reautenticar")
struct ReauthenticationTests {
    @Test(
        "Só avisa à segunda consulta bem-sucedida seguida, e uma vez",
        arguments: [AccountState.tokenExpired, .needsReauthentication])
    func secondRefresh(state: AccountState) {
        var run = SituationRun()

        let first = run.refresh(workConsulted(inState(state)))
        let second = run.refresh(workConsulted(inState(state)))
        let third = run.refresh(workConsulted(inState(state)))

        #expect(first.send.isEmpty)
        #expect(second.send.map(\.kind) == [.reauthentication(accounts: [inState(state)])])
        #expect(third.send.isEmpty)
        #expect(first.withdraw.isEmpty && second.withdraw.isEmpty && third.withdraw.isEmpty)
    }

    @Test("O token expirado e a nova autenticação são uma só situação")
    func oneSituationForBothStates() {
        var run = SituationRun()

        run.refresh(workConsulted(inState(.tokenExpired)))
        let confirmed = run.refresh(workConsulted(inState(.needsReauthentication)))
        let changed = run.refresh(workConsulted(inState(.tokenExpired)))

        #expect(confirmed.send.count == 1)
        #expect(changed.send.isEmpty)
        #expect(changed.withdraw.isEmpty)
    }

    @Test("Uma situação que não vem em duas consultas seguidas nunca avisa")
    func neverConfirmed() {
        var run = SituationRun()

        for _ in 1...3 {
            #expect(run.refresh(workConsulted(inState(.tokenExpired))).send.isEmpty)
            #expect(run.refresh(workConsulted(inState(.active))).send.isEmpty)
        }
        #expect(run.memory?.entries.isEmpty == true)
    }

    @Test("Uma consulta falhada não confirma nem interrompe")
    func failedRefreshDoesNotCount() {
        var run = SituationRun()

        run.refresh(workConsulted(inState(.tokenExpired)))
        let failed = run.refresh(noPoolAnswered)
        let second = run.refresh(workConsulted(inState(.tokenExpired)))

        #expect(failed.send.isEmpty)
        #expect(second.send.count == 1)
    }

    @Test("Acaba quando a conta volta a poder servir ou é desativada", arguments: [AccountState.active, .disabled])
    func endsByState(state: AccountState) {
        var run = SituationRun()
        run.refresh(workConsulted(inState(.tokenExpired)))
        let sent = run.refresh(workConsulted(inState(.tokenExpired)))

        let ended = run.refresh(workConsulted(inState(state)))

        #expect(ended.withdraw == sent.send.map(\.id))
        #expect(run.memory?.entries.isEmpty == true)
        // Uma situação nova volta a avisar, à segunda consulta.
        run.refresh(workConsulted(inState(.tokenExpired)))
        #expect(run.refresh(workConsulted(inState(.tokenExpired))).send.count == 1)
    }

    @Test("Acaba quando a conta sai do pool")
    func endsByLeaving() {
        var run = SituationRun()
        run.refresh(workConsulted(inState(.tokenExpired)))
        let sent = run.refresh(workConsulted(inState(.tokenExpired)))

        let ended = run.refresh(workConsulted())

        #expect(ended.withdraw == sent.send.map(\.id))
        #expect(run.memory?.entries.isEmpty == true)
    }

    @Test("Não acaba por a conta passar a indisponível ou a erro", arguments: [AccountState.unavailable, .error])
    func doesNotEndByOtherStates(state: AccountState) {
        var run = SituationRun()
        run.refresh(workConsulted(inState(.tokenExpired)))
        run.refresh(workConsulted(inState(.tokenExpired)))

        let other = run.refresh(workConsulted(inState(state)))
        run.refresh(workConsulted(inState(.tokenExpired)))
        let back = run.refresh(workConsulted(inState(.tokenExpired)))

        #expect(other.withdraw.isEmpty)
        #expect(back.send.isEmpty)
    }

    @Test(
        "Um pool que não respondeu, sem acesso ou que respondeu em parte não confirma",
        arguments: [
            PoolRead.unreachable(.timedOut),
            .noAccess(.keyRejected),
            .partial(workListing(inState(.tokenExpired), unreadable: 1)),
        ])
    func uncountedPoolDoesNotConfirm(read: PoolRead) {
        var run = SituationRun()

        run.refresh(workConsulted(inState(.tokenExpired)))
        let uncounted = run.refresh(consulted([.work: read]))
        let second = run.refresh(workConsulted(inState(.tokenExpired)))

        #expect(uncounted.send.map(\.kind).filter { if case .reauthentication = $0 { true } else { false } }.isEmpty)
        #expect(second.send.count == 1)
    }

    @Test(
        "Um pool que não respondeu, sem acesso ou que respondeu em parte não acaba",
        arguments: [
            PoolRead.unreachable(.timedOut),
            .noAccess(.keyRejected),
            .partial(workListing(unreadable: 1)),
        ])
    func uncountedPoolDoesNotEnd(read: PoolRead) {
        var run = SituationRun()
        run.refresh(workConsulted(inState(.tokenExpired)))
        let sent = run.refresh(workConsulted(inState(.tokenExpired)))

        let uncounted = run.refresh(consulted([.work: read]))
        let still = run.refresh(workConsulted(inState(.tokenExpired)))

        #expect(!uncounted.withdraw.contains(sent.send[0].id))
        #expect(still.send.isEmpty)
    }

    @Test(
        "Com outro pool por ler, a conta que sai do pool acaba a situação",
        arguments: [PoolRead.unreachable(.timedOut), .noAccess(.noKey), .partial(listing(.personal, unreadable: 1))])
    func leavesWhileAnotherPoolIsUnread(other: PoolRead) {
        var run = SituationRun()
        run.refresh(workConsulted(inState(.tokenExpired)))
        let sent = run.refresh(workConsulted(inState(.tokenExpired)))

        let ended = run.refresh(consulted([.personal: other]))

        #expect(ended.withdraw == sent.send.map(\.id))
    }

    @Test("Com outro pool por ler, a situação que não vem na consulta seguinte não se confirma mais tarde")
    func notConsecutiveWhileAnotherPoolIsUnread() {
        var run = SituationRun()
        let personalOut: [Pool: PoolRead] = [.personal: .noAccess(.noKey)]

        run.refresh(consulted(personalOut.merging([.work: .read(workListing(inState(.tokenExpired)))]) { $1 }))
        run.refresh(consulted(personalOut.merging([.work: .read(workListing(inState(.active)))]) { $1 }))
        let again = run.refresh(consulted(personalOut.merging([.work: .read(workListing(inState(.tokenExpired)))]) { $1 }))

        #expect(again.send.isEmpty)
    }

    @Test("Com outro pool por ler, a conta que volta a servir acaba a situação")
    func endsWhileAnotherPoolIsUnread() {
        var run = SituationRun()
        run.refresh(workConsulted(inState(.tokenExpired)))
        let sent = run.refresh(workConsulted(inState(.tokenExpired)))

        let ended = run.refresh(
            consulted([.work: .read(workListing(inState(.active))), .personal: .noAccess(.noKey)]))

        #expect(ended.withdraw == sent.send.map(\.id))
    }
}

@Suite("Avisos: a pausa por modelo")
struct ModelPauseTests {
    @Test("Só avisa à segunda consulta bem-sucedida seguida, com a hora de fim")
    func secondRefresh() {
        var run = SituationRun()

        let first = run.refresh(workConsulted(paused()))
        let second = run.refresh(workConsulted(paused()))
        let third = run.refresh(workConsulted(paused()))

        #expect(first.send.isEmpty)
        #expect(second.send.map(\.kind) == [.modelPause(paused().modelPauses[0], accounts: [paused()])])
        #expect(third.send.isEmpty)
    }

    @Test("Uma pausa que dura uma só consulta nunca avisa")
    func shortPause() {
        var run = SituationRun()

        for _ in 1...3 {
            #expect(run.refresh(workConsulted(paused())).send.isEmpty)
            #expect(run.refresh(workConsulted(account("m…@example.org"))).send.isEmpty)
        }
    }

    @Test("Acaba quando a pausa deixa de vir numa consulta")
    func ends() {
        var run = SituationRun()
        run.refresh(workConsulted(paused()))
        let sent = run.refresh(workConsulted(paused()))

        let ended = run.refresh(workConsulted(account("m…@example.org")))
        let after = run.refresh(workConsulted(account("m…@example.org")))

        #expect(ended.withdraw == sent.send.map(\.id))
        #expect(after.withdraw.isEmpty)
    }

    @Test("Não volta a avisar antes da hora de fim anunciada, mesmo que a pausa desapareça e volte")
    func notBeforeAnnouncedEnd() {
        var run = SituationRun()
        run.refresh(workConsulted(paused(ends: 6 * hour)))
        #expect(run.refresh(workConsulted(paused(ends: 6 * hour))).send.count == 1)
        run.refresh(workConsulted(account("m…@example.org")))

        // Volta uma hora depois, com outro fim, e fica.
        let again = run.refresh(workConsulted(paused(ends: 8 * hour)), after: hour)
        let stays = run.refresh(workConsulted(paused(ends: 8 * hour)))
        #expect(again.send.isEmpty && stays.send.isEmpty)
        #expect(again.withdraw.isEmpty && stays.withdraw.isEmpty)

        // Passada a hora anunciada no aviso anterior, a pausa que continua avisa.
        let afterEnd = run.refresh(workConsulted(paused(ends: 8 * hour)), after: 5 * hour)
        let confirmed = run.refresh(workConsulted(paused(ends: 8 * hour)))
        #expect(afterEnd.send.isEmpty)
        #expect(confirmed.send.count == 1)
    }

    @Test("Cada modelo é uma situação")
    func perModel() {
        var run = SituationRun()
        let both = account(
            "m…@example.org",
            pauses: [
                ModelPause(model: "claude-opus", until: queryNow.addingTimeInterval(hour), httpStatus: 429),
                ModelPause(model: "claude-sonnet", until: queryNow.addingTimeInterval(hour), httpStatus: 429),
            ])

        run.refresh(workConsulted(paused()))
        let outcome = run.refresh(workConsulted(both))

        // O opus confirma-se; o sonnet veio agora pela primeira vez.
        #expect(outcome.send.count == 1)
        #expect(run.refresh(workConsulted(both)).send.count == 1)
    }

    @Test("Uma pausa que vem repetida na mesma consulta não se confirma sozinha")
    func repeatedInOneRefresh() {
        var run = SituationRun()
        let pause = paused().modelPauses[0]
        let twice = account("m…@example.org", pauses: [pause, pause])

        #expect(run.refresh(workConsulted(twice)).send.isEmpty)
        #expect(run.refresh(workConsulted(twice)).send.count == 1)
    }

    @Test("Uma pausa cujo fim já passou não está em curso")
    func pastPause() {
        var run = SituationRun()

        run.refresh(workConsulted(paused(ends: -minute)))
        #expect(run.refresh(workConsulted(paused(ends: -minute))).send.isEmpty)
    }

    @Test("Uma pausa que continua para lá da hora anunciada não sai nem volta a avisar")
    func continuesPastAnnouncedEnd() {
        var run = SituationRun()
        run.refresh(workConsulted(paused(ends: hour)))
        let sent = run.refresh(workConsulted(paused(ends: hour)))

        // O pool prolonga a pausa, que nunca deixa de vir.
        let extended = run.refresh(workConsulted(paused(ends: 3 * hour)), after: hour)
        let still = run.refresh(workConsulted(paused(ends: 3 * hour)))
        let ended = run.refresh(workConsulted(account("m…@example.org")))

        #expect(extended.send.isEmpty && extended.withdraw.isEmpty)
        #expect(still.send.isEmpty && still.withdraw.isEmpty)
        #expect(ended.withdraw == sent.send.map(\.id))
        // A hora anunciada já passou: nada fica na memória.
        #expect(run.memory?.entries.isEmpty == true)
    }

    @Test("Com outro pool por ler, a pausa que deixa de vir acaba")
    func endsWhileAnotherPoolIsUnread() {
        var run = SituationRun()
        run.refresh(workConsulted(paused()))
        let sent = run.refresh(workConsulted(paused()))

        let ended = run.refresh(
            consulted([.work: .read(workListing(account("m…@example.org"))), .personal: .noAccess(.noKey)]))

        #expect(ended.withdraw == sent.send.map(\.id))
    }

    @Test(
        "Um pool que não respondeu, sem acesso ou que respondeu em parte não confirma nem acaba as pausas das suas contas",
        arguments: [
            PoolRead.unreachable(.timedOut),
            .noAccess(.keyRejected),
            .partial(workListing(account("m…@example.org"), unreadable: 1)),
        ])
    func uncountedPool(read: PoolRead) {
        var run = SituationRun()

        run.refresh(workConsulted(paused()))
        let unconfirmed = run.refresh(consulted([.work: read]))
        let sent = run.refresh(workConsulted(paused()))
        let unended = run.refresh(consulted([.work: read]))

        #expect(unconfirmed.send.allSatisfy { if case .modelPause = $0.kind { false } else { true } })
        #expect(sent.send.count == 1)
        #expect(!unended.withdraw.contains(sent.send[0].id))
        #expect(run.refresh(workConsulted(paused())).send.isEmpty)
    }
}

@Suite("Avisos: o pool que deixou de responder")
struct PoolUnreachableTests {
    private let workDown = consulted([.work: .unreachable(.timedOut)])

    @Test("Só avisa à segunda consulta bem-sucedida seguida, e uma vez")
    func secondRefresh() {
        var run = SituationRun()

        let first = run.refresh(workDown)
        let second = run.refresh(workDown)
        let third = run.refresh(workDown)

        #expect(first.send.isEmpty)
        #expect(second.send.map(\.kind) == [.poolUnreachable(.work)])
        #expect(third.send.isEmpty)
    }

    @Test("Um soluço de uma consulta nunca avisa")
    func hiccup() {
        var run = SituationRun()

        for _ in 1...3 {
            #expect(run.refresh(workDown).send.isEmpty)
            #expect(run.refresh(consulted()).send.isEmpty)
        }
    }

    @Test("Acaba quando o pool responde, no todo ou em parte")
    func ends() {
        for answer in [PoolRead.read(listing(.work)), .partial(listing(.work, unreadable: 1))] {
            var run = SituationRun()
            run.refresh(workDown)
            let sent = run.refresh(workDown)

            let ended = run.refresh(consulted([.work: answer]))

            #expect(ended.withdraw == sent.send.map(\.id))
            #expect(run.memory?.entries.isEmpty == true)
        }
    }

    @Test("Os três sem resposta não dão aviso, e não confirmam")
    func noPoolAnswers() {
        var run = SituationRun()

        #expect(run.refresh(noPoolAnswered).send.isEmpty)
        #expect(run.refresh(noPoolAnswered).send.isEmpty)
        #expect(run.refresh(workDown).send.isEmpty)
        #expect(run.refresh(noPoolAnswered).send.isEmpty)
        #expect(run.refresh(workDown).send.map(\.kind) == [.poolUnreachable(.work)])
    }

    @Test("Um pool sem acesso não dá aviso")
    func noAccess() {
        var run = SituationRun()
        let noAccess = consulted([.work: .noAccess(.noKey), .personal: .noAccess(.keyRejected)])

        for _ in 1...3 {
            let outcome = run.refresh(noAccess)
            #expect(outcome.send.isEmpty)
            #expect(outcome.withdraw.isEmpty)
        }
    }

    @Test("Dois pools sem resposta, com o terceiro a responder, dão um aviso cada")
    func twoPools() {
        var run = SituationRun()
        let twoDown = consulted([.work: .unreachable(.timedOut), .personal: .unreachable(.noConnection)])

        run.refresh(twoDown)
        let outcome = run.refresh(twoDown)

        #expect(outcome.send.map(\.kind) == [.poolUnreachable(.personal), .poolUnreachable(.work)])
    }
}
