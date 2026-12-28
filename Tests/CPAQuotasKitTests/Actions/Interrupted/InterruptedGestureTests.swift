import Foundation
import Testing

@testable import CPAQuotasKit

// Os dois gestos da ação interrompida: «Keep As Is», que aceita o estado em que
// ficou e fecha a ação no registo, e «Restore Previous State», que repõe pelo
// caminho comum, com os passos e o resultado de qualquer ação.

@MainActor
@Suite("Os gestos da ação interrompida")
struct InterruptedGestureTests {
    /// Uma desativação do Walter que ficou aplicada sem desfecho no registo.
    private func interruptedDisable() async throws -> (InterruptedBench, ChangeLogEntry) {
        let bench = InterruptedBench()
        let entry = try await bench.intent(.disable, [("walter@example.com", ChangeLogFields(disabled: true))])
        bench.api.change("walter@example.com", in: .work) { $0.disabled = true }
        bench.driver.openInterruptedAction()
        _ = try #require(await bench.shown())
        return (bench, entry)
    }

    @Test("«Keep As Is» fecha a ação no registo sem escrever nada, e a app não volta a perguntar")
    func keepAsIs() async throws {
        let (bench, entry) = try await interruptedDisable()
        var closed = false
        bench.driver.onClose = { closed = true }

        bench.driver.keepAsIs()
        await eventually("a janela fecha") { bench.driver.phase == nil }


        #expect(closed)
        #expect(bench.log.events.last == .outcome(.kept, of: entry.id))
        #expect(bench.writes.isEmpty)
        #expect(bench.api.credential("walter@example.com", in: .work)?.disabled == true)
        // No arranque seguinte não há nada a rever.
        #expect(!bench.driver.openInterruptedAction())
    }

    @Test("Sem o desfecho no registo, «Keep As Is» di-lo, e a ação fica por rever")
    func keepAsIsNotSaved() async throws {
        let bench = DriverBench()
        let entry = ChangeLogEntry(
            id: UUID(), time: bench.clock.now, pool: .work, provider: .claude, action: .disable,
            accounts: [ChangeLogAccount(try await bench.account(), after: ChangeLogFields(disabled: true))])
        let driver = ActionDriver(
            store: bench.store,
            seams: ActionSeams(
                reader: bench.reader, clock: bench.clock, changeLog: OutcomeRefusingLog(entry: entry), listener: nil))
        driver.openInterruptedAction()
        await eventually("a janela mostra a ação interrompida") {
            if case .interrupted = driver.phase { true } else { false }
        }

        driver.keepAsIs()
        await eventually("a janela di-lo") {
            if case .stopped = driver.phase { true } else { false }
        }

        guard case .stopped(let stop) = driver.phase else { return }
        #expect(stop == .changeLogNotSaved(.work))
        #expect(bench.api.actionRequests.isEmpty)
    }

    @Test("Fechar a janela, ou o Esc, não decide por ninguém")
    func closingDoesNothing() async throws {
        let (bench, _) = try await interruptedDisable()

        bench.driver.close()

        #expect(bench.interrupted != nil)
        #expect(bench.log.outcomes.isEmpty)
        #expect(bench.writes.isEmpty)
    }

    @Test("«Restore Previous State» repõe a conta, verifica e fecha a ação no registo")
    func restoreDisable() async throws {
        let (bench, entry) = try await interruptedDisable()
        let readsBefore = bench.api.listingReads(of: .work)
        let otherReadsBefore = bench.api.listingReads(of: .personal)

        bench.driver.restorePreviousState()
        await bench.bench.end()

        let result = try #require(bench.result)
        #expect(result.mark == .done)
        #expect(result.title == "Enabled Claude · w…@example.com in Work")
        #expect(result.body == "Verified: Work changed. Personal and Studio did not change.")
        #expect(bench.api.credential("walter@example.com", in: .work)?.disabled == false)
        // Uma só escrita, `disabled` como estava, depois de voltar a ler o alvo.
        #expect(bench.writes.count == 1)
        #expect(bench.writes.first?.path == ActionRoute.credentialStatus.path)
        #expect(bench.writes.first?.fields?["disabled"] == AnyHashable(false))
        // Entre o gesto e a escrita, o alvo foi lido outra vez; depois dela, verificado.
        let requests = bench.api.requests
        let write = try #require(requests.firstIndex { $0.method == .patch })
        let readsUntilTheWrite = requests[..<write].count { $0.isListing && $0.pool == .work }
        #expect(readsUntilTheWrite > readsBefore)
        // As leituras da reposição começam depois do gesto: os três pools.
        #expect(requests[..<write].count { $0.isListing && $0.pool == .personal } > otherReadsBefore)
        #expect(requests[write...].contains { $0.isListing && $0.pool == .work })
        // A intenção que já estava serve a reposição: o desfecho fecha-a.
        #expect(bench.log.intents.map(\.id) == [entry.id])
        #expect(bench.log.events.last == .outcome(.restored, of: entry.id))
        // A janela fecha só pelo gesto, e não volta a perguntar.
        bench.driver.close()
        #expect(bench.driver.phase == nil)
        #expect(!bench.driver.openInterruptedAction())
    }

    @Test("A reposição mostra os passos de qualquer ação")
    func restoreShowsTheSteps() async throws {
        let (bench, _) = try await interruptedDisable()
        bench.api.hold { $0.method == .patch }

        bench.driver.restorePreviousState()
        await eventually("os passos aparecem") {
            if case .steps(let steps) = bench.driver.phase { steps.steps.count == 2 } else { false }
        }

        guard case .steps(let steps) = bench.driver.phase else { return }
        #expect(steps.title == "Enable Claude · w…@example.com in Work?")
        #expect(steps.steps.map(\.kind) == [.targetUnchanged(.work, since: .interruptedAction), .writing("Enabling…")])
        #expect(ActionWording.step(steps.steps[0].kind) == "Work unchanged since the window showed it")
        #expect(bench.driver.phase?.isRunning == true)
        bench.api.release()
        await bench.bench.end()
    }

    @Test("Uma reposição que o pool recusa diz que não se fez e fecha a ação no registo")
    func restoreRefused() async throws {
        let (bench, entry) = try await interruptedDisable()
        bench.api.nextWrites(.refuse(status: 500))

        bench.driver.restorePreviousState()
        await bench.bench.end()

        let result = try #require(bench.result)
        #expect(result.mark == .notDone)
        #expect(result.title == "Could not enable Claude · w…@example.com in Work")
        #expect(result.body == "Work did not confirm the change. Nothing changed.")
        #expect(bench.api.credential("walter@example.com", in: .work)?.disabled == true)
        #expect(bench.log.intents.map(\.id) == [entry.id])
        #expect(bench.log.events.last == .outcome(.notRestored, of: entry.id))
    }

    @Test("Uma reposição que falha e volta a deixar a conta como a ação a deixou diz que não se repôs, e fecha a ação")
    func restoreFailsBackToWhereTheActionLeftIt() async throws {
        let (bench, entry) = try await interruptedDisable()
        // Enquanto a app escreve, alguém muda a Dora no Work: a reposição não se
        // confirma, e o caminho comum devolve o Walter a desativado.
        bench.api.before({ $0.method == .patch }) { api in
            api.change("dora@example.org", in: .work) { $0.priority = 5 }
        }

        bench.driver.restorePreviousState()
        await bench.bench.end()

        let result = try #require(bench.result)
        #expect(result.mark == .notDone)
        #expect(result.title == "Could not restore Claude · w…@example.com in Work")
        #expect(result.body == "Work did not confirm the change. The account is as CPA Quotas left it. Nothing changed.")
        #expect(!result.offersTryAgain)
        #expect(bench.api.credential("walter@example.com", in: .work)?.disabled == true)
        #expect(bench.writes.map { $0.fields?["disabled"] } == [AnyHashable(false), AnyHashable(true)])
        // A ação fica fechada no registo, e a app não volta a perguntar.
        #expect(bench.log.intents.map(\.id) == [entry.id])
        #expect(bench.log.events.last == .outcome(.notRestored, of: entry.id))
        bench.driver.close()
        #expect(!bench.reopened().driver.openInterruptedAction())
    }

    @Test("Com outro pool mudado durante a reposição, o resultado di-lo em vez de «Nothing changed.»")
    func restoreFailsBackWithAnotherPoolChanged() async throws {
        let (bench, entry) = try await interruptedDisable()
        bench.api.before({ $0.method == .patch }) { api in
            api.change("ana@example.com", in: .personal) { $0.disabled = true }
        }

        bench.driver.restorePreviousState()
        await bench.bench.end()

        let result = try #require(bench.result)
        #expect(result.title == "Could not restore Claude · w…@example.com in Work")
        #expect(result.body == "Personal changed during the action. The account is as CPA Quotas left it.")
        #expect(bench.api.credential("walter@example.com", in: .work)?.disabled == true)
        #expect(bench.log.events.last == .outcome(.notRestored, of: entry.id))
    }

    @Test("Uma reposição de prioridades que falha e volta à ordem em que a ação a deixou diz que não se repôs")
    func restorePrioritiesFailsBackToWhereTheActionLeftIt() async throws {
        let bench = InterruptedBench()
        let entry = try await bench.intent(
            .changePriorities,
            [("dora@example.org", ChangeLogFields(priority: 2)), ("walter@example.com", ChangeLogFields(priority: 1))])
        bench.api.change("dora@example.org", in: .work) { $0.priority = 2 }
        bench.api.change("walter@example.com", in: .work) { $0.priority = 1 }
        bench.driver.openInterruptedAction()
        _ = try #require(await bench.shown())
        // A primeira escrita aplica-se sem resposta: as seguintes não saem, e o
        // caminho comum desfaz a que ficou.
        bench.api.nextWrites(.applyWithoutAnswer)

        bench.driver.restorePreviousState()
        await bench.bench.end()

        let result = try #require(bench.result)
        #expect(result.mark == .notDone)
        #expect(result.title == "Could not restore Claude priorities in Work")
        #expect(result.body == "Work did not confirm the change. The order is as CPA Quotas left it. Nothing changed.")
        #expect(bench.api.credential("dora@example.org", in: .work)?.priority == 2)
        #expect(bench.api.credential("walter@example.com", in: .work)?.priority == 1)
        #expect(bench.log.events.last == .outcome(.notRestored, of: entry.id))
    }

    @Test("Uma reposição de prioridades desfeita porque outro pool mudou di-lo, com a ordem como a ação a deixou")
    func restorePrioritiesFailsBackWithAnotherPoolChanged() async throws {
        let bench = InterruptedBench()
        let entry = try await bench.intent(
            .changePriorities,
            [("dora@example.org", ChangeLogFields(priority: 2)), ("walter@example.com", ChangeLogFields(priority: 1))])
        bench.api.change("dora@example.org", in: .work) { $0.priority = 2 }
        bench.api.change("walter@example.com", in: .work) { $0.priority = 1 }
        bench.driver.openInterruptedAction()
        _ = try #require(await bench.shown())
        // Enquanto a app repõe a ordem, alguém muda o Personal: a reposição não
        // se confirma, e o caminho comum devolve a ordem à que a ação deixou.
        bench.api.before({ $0.method == .patch }) { api in
            api.change("ana@example.com", in: .personal) { $0.disabled = true }
        }

        bench.driver.restorePreviousState()
        await bench.bench.end()

        let result = try #require(bench.result)
        #expect(result.mark == .notDone)
        #expect(result.title == "Could not restore Claude priorities in Work")
        #expect(result.body == "Personal changed during the action. The order is as CPA Quotas left it.")
        #expect(bench.api.credential("dora@example.org", in: .work)?.priority == 2)
        #expect(bench.api.credential("walter@example.com", in: .work)?.priority == 1)
        #expect(bench.log.events.last == .outcome(.notRestored, of: entry.id))
    }

    @Test("Uma reposição que fica a meio de novo deixa a ação por rever no arranque seguinte")
    func restoreInterruptedAgain() async throws {
        let (bench, entry) = try await interruptedDisable()
        // A app fecha depois de escrever e antes de registar o desfecho.
        bench.api.hold { $0.method == .patch }

        bench.driver.restorePreviousState()
        await eventually("a escrita sai") { !bench.writes.isEmpty }

        #expect(bench.log.outcomes.isEmpty)
        let next = bench.reopened()
        #expect(next.driver.openInterruptedAction())
        let interrupted = try #require(await next.shown())
        #expect(interrupted.entry.id == entry.id)
        bench.api.release()
        await bench.bench.end()
    }

    @Test("Uma reativação reposta volta a desativar a conta")
    func restoreEnable() async throws {
        var pools = DriverBench.pools
        pools[.work] = [FakeCredential("walter@example.com", disabled: true, priority: 2), FakeCredential("dora@example.org")]
        let bench = InterruptedBench(pools)
        let entry = try await bench.intent(.enable, [("walter@example.com", ChangeLogFields(disabled: false))])
        bench.api.change("walter@example.com", in: .work) { $0.disabled = false }
        bench.driver.openInterruptedAction()
        _ = try #require(await bench.shown())

        bench.driver.restorePreviousState()
        await bench.bench.end()

        let result = try #require(bench.result)
        #expect(result.title == "Disabled Claude · w…@example.com in Work")
        #expect(bench.api.credential("walter@example.com", in: .work)?.disabled == true)
        #expect(bench.writes.first?.fields?["disabled"] == AnyHashable(true))
        #expect(bench.log.events.last == .outcome(.restored, of: entry.id))
    }

    @Test("Repor uma reativação que deixa o provider sem contas a servir mostra o aviso destacado, e continua permitido")
    func restoreEnableWarnsWhenNoAccountServes() async throws {
        var pools = DriverBench.pools
        pools[.work] = [
            FakeCredential("walter@example.com", disabled: true, priority: 2),
            FakeCredential("dora@example.org", disabled: true),
        ]
        let bench = InterruptedBench(pools)
        let entry = try await bench.intent(.enable, [("walter@example.com", ChangeLogFields(disabled: false))])
        bench.api.change("walter@example.com", in: .work) { $0.disabled = false }
        bench.driver.openInterruptedAction()
        let interrupted = try #require(await bench.shown())

        #expect(interrupted.warning == "No Claude account will be able to serve in Work. Claude requests to Work will fail.")
        #expect(interrupted.restoreIsDestructive)
        #expect(interrupted.canRestore)

        bench.driver.restorePreviousState()
        await bench.bench.end()
        #expect(bench.api.credential("walter@example.com", in: .work)?.disabled == true)
        #expect(bench.log.events.last == .outcome(.restored, of: entry.id))
    }

    @Test("Repor uma reativação com outra conta a servir desativa sem aviso destacado, com o botão destrutivo")
    func restoreEnableWithAnotherServing() async throws {
        var pools = DriverBench.pools
        pools[.work] = [FakeCredential("walter@example.com", disabled: true, priority: 2), FakeCredential("dora@example.org")]
        let bench = InterruptedBench(pools)
        try await bench.intent(.enable, [("walter@example.com", ChangeLogFields(disabled: false))])
        bench.api.change("walter@example.com", in: .work) { $0.disabled = false }
        bench.driver.openInterruptedAction()
        let interrupted = try #require(await bench.shown())

        #expect(interrupted.warning == nil)
        #expect(interrupted.restoreIsDestructive)
    }

    @Test("Repor uma desativação reativa: sem aviso destacado e sem botão destrutivo")
    func restoreDisableIsNotDestructive() async throws {
        let (bench, _) = try await interruptedDisable()
        let interrupted = try #require(bench.interrupted)

        #expect(interrupted.warning == nil)
        #expect(!interrupted.restoreIsDestructive)
    }

    @Test("Uma mudança de prioridades reposta volta à ordem de antes")
    func restorePriorities() async throws {
        let bench = InterruptedBench()
        let entry = try await bench.intent(
            .changePriorities,
            [("dora@example.org", ChangeLogFields(priority: 2)), ("walter@example.com", ChangeLogFields(priority: 1))])
        bench.api.change("dora@example.org", in: .work) { $0.priority = 2 }
        bench.driver.openInterruptedAction()
        _ = try #require(await bench.shown())

        bench.driver.restorePreviousState()
        await bench.bench.end()

        let result = try #require(bench.result)
        #expect(result.title == "Changed Claude priorities in Work")
        #expect(
            result.body
                == "Verified: the order in Work is now w…@example.com, then d…@example.org. Personal and Studio did not change. Sessions in progress stay on the account they are on.")
        #expect(bench.api.credential("dora@example.org", in: .work)?.priority == 1)
        #expect(bench.api.credential("walter@example.com", in: .work)?.priority == 2)
        // Só a conta que ficou diferente do registado.
        #expect(bench.writes.count == 1)
        #expect(bench.writes.first?.fields?["priority"] == AnyHashable(1))
        #expect(bench.log.events.last == .outcome(.restored, of: entry.id))
    }

    @Test("Com o estado de antes já no pool, não há nada a repor")
    func nothingToRestore() async throws {
        let bench = InterruptedBench()
        // A app fechou antes de a escrita chegar ao pool.
        try await bench.intent(.disable, [("walter@example.com", ChangeLogFields(disabled: true))])
        bench.driver.openInterruptedAction()
        let interrupted = try #require(await bench.shown())

        #expect(!interrupted.canRestore)
        bench.driver.restorePreviousState()
        await settle()

        #expect(bench.interrupted != nil)
        #expect(bench.writes.isEmpty)
        #expect(bench.log.outcomes.isEmpty)
    }

    @Test("Com a conta fora do pool, não há nada a repor e a janela di-lo")
    func accountLeft() async throws {
        let bench = InterruptedBench()
        try await bench.intent(.disable, [("walter@example.com", ChangeLogFields(disabled: true))])
        bench.api.remove("walter@example.com", from: .work)
        bench.driver.openInterruptedAction()
        let interrupted = try #require(await bench.shown())

        #expect(!interrupted.canRestore)
        let frames = InterruptedWording.frames(of: interrupted)
        #expect(frames.now == ["Claude · w…@example.com is no longer in Work."])
        #expect(frames.before == ["Claude · w…@example.com · Active"])
    }

    @Test("Com o pool mudado entre a leitura e a escrita, nada se escreve e «Review» volta à ação interrompida")
    func changedBeforeWriting() async throws {
        let (bench, entry) = try await interruptedDisable()
        // Outra pessoa muda a Dora entre a janela e a reposição.
        bench.api.change("dora@example.org", in: .work) { $0.priority = 5 }

        bench.driver.restorePreviousState()
        await eventually("a recusa aparece") {
            if case .changed = bench.driver.phase { true } else { false }
        }
        #expect(bench.writes.isEmpty)
        guard case .changed(let changed) = bench.driver.phase else { return }
        #expect(ActionWording.changedTitle(of: changed) == "Work changed since the window showed it")
        #expect(ActionWording.changedClosing(of: changed) == "Nothing was written. Review the new state and choose again.")

        bench.driver.review()
        let interrupted = try #require(await bench.shown())
        #expect(interrupted.entry.id == entry.id)
        #expect(interrupted.now.accounts.contains { $0.priority == 5 })
        #expect(bench.log.outcomes.isEmpty)
    }
}


/// Um registo com uma intenção sem desfecho que não consegue guardar mais nada.
private struct OutcomeRefusingLog: ChangeLog {
    let entry: ChangeLogEntry

    func record(_ entry: ChangeLogEntry) throws { throw CocoaError(.fileWriteNoPermission) }
    func recordOutcome(_ outcome: ChangeLogOutcome, of id: ChangeLogEntry.ID) throws {
        throw CocoaError(.fileWriteNoPermission)
    }
    func entries() throws -> [ChangeLogEntry] { [entry] }
}
