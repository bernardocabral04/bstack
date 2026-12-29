import Foundation
import Testing

@testable import CPAQuotasKit

/// Um Work com uma situação de cada tipo em curso: uma quota nos 18%, uma conta
/// a reautenticar e uma pausa por modelo com fim daqui a 6 horas; e o
/// Studio sem resposta.
private func everythingInCourse(at now: Date, quota: Double = 18) -> Refresh {
    let pause = ModelPause(model: "claude-opus", until: now.addingTimeInterval(6 * hour), httpStatus: 429)
    return consulted([
        .work: .read(
            listing(
                .work,
                quotaAccount(quota, at: now, address: "w…@example.com"),
                account("r…@example.org", provider: .codex, state: .tokenExpired),
                account("m…@example.org", pauses: [pause])
            )),
        .studio: .unreachable(.timedOut),
    ])
}

/// O mesmo Work com tudo acabado, e o Studio a responder.
private func everythingOver(at now: Date) -> Refresh {
    workConsulted(
        quotaAccount(80, at: now, address: "w…@example.com"),
        account("r…@example.org", provider: .codex, state: .active),
        account("m…@example.org")
    )
}

@Suite("Avisos: o ponto de partida")
struct StartingPointTests {
    @Test("Sem memória, o que está em curso na primeira consulta bem-sucedida fica como já avisado")
    func nothingNotifies() {
        var run = SituationRun(memory: nil)

        for _ in 1...3 {
            let outcome = run.refresh(everythingInCourse(at: run.now))
            #expect(outcome.send.isEmpty)
            #expect(outcome.withdraw.isEmpty)
        }
        #expect(run.memory != nil)
    }

    @Test("O que vem de um pool que respondeu em parte também fica no ponto de partida")
    func partialPoolAtTheStartingPoint() {
        var run = SituationRun(memory: nil)
        let accounts = [
            quotaAccount(18, at: run.now, address: "w…@example.com"),
            account("r…@example.org", provider: .codex, state: .tokenExpired),
        ]
        let partial = PoolListing(pool: .work, version: nil, accounts: accounts, unreadableAccountCount: 1)
        run.refresh(consulted([.work: .partial(partial)]))

        // Lido por inteiro logo a seguir, nada do que já estava em curso avisa.
        for _ in 1...2 {
            let whole = workConsulted(
                quotaAccount(18, at: run.now, address: "w…@example.com"),
                account("r…@example.org", provider: .codex, state: .tokenExpired))
            #expect(run.refresh(whole).send.isEmpty)
        }
    }

    @Test("Uma conta que arranca nos 18% ainda avisa aos 5%")
    func stillNotifiesCritical() {
        var run = SituationRun(memory: nil)
        run.refresh(everythingInCourse(at: run.now, quota: 18))

        let outcome = run.refresh(everythingInCourse(at: run.now, quota: 4))

        #expect(outcome.thresholds == [.critical])
    }

    @Test("Só avisa o que aparecer depois do ponto de partida")
    func whatComesLaterNotifies() {
        var run = SituationRun(memory: nil)
        run.refresh(consulted())

        #expect(run.refresh(everythingInCourse(at: run.now)).thresholds == [.attention])
        // As outras três situações avisam à segunda consulta seguida.
        #expect(run.refresh(everythingInCourse(at: run.now)).send.count == 3)
    }

    @Test("Uma consulta falhada não é o ponto de partida: continua a faltar a memória")
    func failedRefreshIsNotTheStartingPoint() {
        var run = SituationRun(memory: nil)

        let failed = run.refresh(noPoolAnswered)
        #expect(failed.memory == nil)

        #expect(run.refresh(everythingInCourse(at: run.now)).send.isEmpty)
        #expect(run.refresh(everythingInCourse(at: run.now)).send.isEmpty)
    }

    @Test("O que ficou no ponto de partida acaba como qualquer situação")
    func startingPointSituationsEnd() {
        var run = SituationRun(memory: nil)
        run.refresh(everythingInCourse(at: run.now))

        run.refresh(everythingOver(at: run.now))

        // Fica a quota, até 24 horas depois da reposição, e a pausa, até à hora anunciada.
        #expect(run.memory?.entries.count == 2)
        // Acabadas, as mesmas situações avisam se voltarem.
        run.refresh(everythingInCourse(at: run.now.addingTimeInterval(7 * hour)), after: 7 * hour)
        #expect(run.refresh(everythingInCourse(at: run.now)).send.count == 3)
    }
}

@Suite("Avisos: a memória, o reinício e a suspensão")
struct SituationMemoryTests {
    @Test("Guarda, por situação, só um hash, o que já avisou e a hora em que se esquece")
    func holdsOnlyHashes() {
        var run = SituationRun()
        run.refresh(everythingInCourse(at: run.now))
        // A hora de fim que o aviso da pausa anuncia.
        let pauseEnd = run.now.addingTimeInterval(6 * hour)
        run.refresh(everythingInCourse(at: run.now))
        let memory = run.memory!
        let reset = queryNow.addingTimeInterval(3 * day)

        #expect(memory.entries.count == 4)
        #expect(
            Set(memory.entries.values) == [
                SituationMemory.Entry(mark: .notifiedThreshold(.attention, holdsNotice: true), forgetAt: reset.addingTimeInterval(24 * hour)),
                SituationMemory.Entry(mark: .notified, forgetAt: nil),
                SituationMemory.Entry(mark: .notified, forgetAt: pauseEnd),
            ])
        for hash in memory.entries.keys {
            // O início do hash do pool e o SHA-256 do que identifica a situação.
            #expect(hash.hex.count == 16 + 64)
            #expect(hash.hex.allSatisfy { $0.isHexDigit })
        }
        // Nem endereços, nem `name`, nem modelos, nem pools.
        let written = String(reflecting: memory)
        for secret in ["example", "claude", "codex", "opus", "Work", "Studio"] {
            #expect(!written.contains(secret))
        }
    }

    @Test("Uma situação por confirmar fica na memória sem hora nem aviso")
    func pendingEntry() {
        var run = SituationRun()

        run.refresh(workConsulted(account("r…@example.org", state: .tokenExpired)))

        #expect(Array(run.memory!.entries.values) == [SituationMemory.Entry(mark: .seenOnce, forgetAt: nil)])
    }

    @Test("Com a memória de um arranque anterior, reiniciar não repete avisos")
    func restartDoesNotRepeat() {
        var before = SituationRun()
        before.refresh(everythingInCourse(at: before.now))
        #expect(before.refresh(everythingInCourse(at: before.now)).send.count == 3)

        // A app reinicia: só a memória passa para o arranque seguinte.
        var after = SituationRun(memory: before.memory, now: before.now.addingTimeInterval(hour))

        for _ in 1...3 {
            let outcome = after.refresh(everythingInCourse(at: after.now))
            #expect(outcome.send.isEmpty)
            #expect(outcome.withdraw.isEmpty)
        }
    }

    @Test("O que surgiu com a app fechada avisa ao arrancar")
    func whatAroseWhileClosedNotifies() {
        var before = SituationRun()
        before.refresh(everythingOver(at: before.now))
        before.refresh(workConsulted(account("r…@example.org", provider: .codex, state: .tokenExpired)))

        var after = SituationRun(memory: before.memory, now: before.now.addingTimeInterval(8 * hour))
        let first = after.refresh(everythingInCourse(at: after.now))
        let second = after.refresh(everythingInCourse(at: after.now))

        // A quota avisa na primeira medição atual; a conta a reautenticar já
        // tinha vindo numa consulta, e esta é a segunda seguida.
        #expect(first.thresholds == [.attention])
        #expect(first.send.count == 2)
        // A pausa e o pool, que vieram agora pela primeira vez, confirmam-se à segunda.
        #expect(second.send.count == 2)
    }

    @Test("Um aviso retira-se depois de reiniciar: o identificador vem da situação")
    func withdrawsAfterRestart() {
        var before = SituationRun()
        before.refresh(everythingInCourse(at: before.now))
        let sent = before.refresh(everythingInCourse(at: before.now))

        var after = SituationRun(memory: before.memory, now: before.now.addingTimeInterval(hour))
        let ended = after.refresh(everythingOver(at: after.now))

        // A quota não acaba por subir: sai 24 horas depois da reposição.
        let confirmed = sent.send.filter { if case .quotaThreshold = $0.kind { false } else { true } }
        #expect(Set(ended.withdraw) == Set(confirmed.map(\.id)))
    }

    @Test("Depois de uma suspensão, a primeira consulta avisa do que está em curso e ainda não avisou")
    func afterSleep() {
        var run = SituationRun()
        run.refresh(everythingOver(at: run.now))
        run.refresh(workConsulted(account("r…@example.org", provider: .codex, state: .tokenExpired)))

        // O Mac dorme 8 horas; a cadência parou, e não houve consultas.
        let woke = run.refresh(everythingInCourse(at: run.now.addingTimeInterval(8 * hour)), after: 8 * hour)

        // A quota avisa logo, e a conta a reautenticar confirma-se: já tinha vindo
        // numa consulta antes da suspensão.
        #expect(woke.thresholds == [.attention])
        #expect(woke.send.map(\.kind).contains { if case .reauthentication = $0 { true } else { false } })
        #expect(woke.send.count == 2)
        // A pausa e o pool sem resposta vieram agora pela primeira vez: como o
        // ícone, veem-se logo, e o aviso chega à segunda consulta seguida.
        let next = run.refresh(everythingInCourse(at: run.now))
        #expect(next.send.map(\.kind).contains(.poolUnreachable(.studio)))
        #expect(next.send.count == 2)
        // Depois disso nada repete.
        #expect(run.refresh(everythingInCourse(at: run.now)).send.isEmpty)
    }

    @Test("O que começou e acabou durante a suspensão nunca avisa")
    func startedAndEndedWhileAsleep() {
        var run = SituationRun()
        run.refresh(everythingOver(at: run.now))

        // Durante a suspensão a conta precisou de reautenticar e foi reautenticada,
        // e a quota desceu e foi reposta: nenhuma consulta o viu.
        for _ in 1...3 {
            let outcome = run.refresh(everythingOver(at: run.now.addingTimeInterval(8 * hour)), after: 8 * hour)
            #expect(outcome.send.isEmpty)
            #expect(outcome.withdraw.isEmpty)
        }
    }
}
