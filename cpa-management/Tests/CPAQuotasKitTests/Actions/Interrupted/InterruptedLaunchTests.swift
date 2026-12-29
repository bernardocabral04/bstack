import Foundation
import Testing

@testable import CPAQuotasKit

// O arranque com uma ação interrompida: uma intenção sem desfecho no registo de
// alterações abre a janela da ação por si, com o estado de agora e o de antes,
// e a app não escreve nada sem o gesto.

@MainActor
@Suite("O arranque com uma ação interrompida")
struct InterruptedLaunchTests {
    @Test("Uma mudança de prioridades a meio abre a janela por si, com a ordem de agora e a de antes")
    func changingPriorities() async throws {
        let bench = InterruptedBench()
        // A troca do Walter e da Dora: a Dora já subiu, o Walter ainda não desceu.
        try await bench.intent(
            .changePriorities,
            [("dora@example.org", ChangeLogFields(priority: 2)), ("walter@example.com", ChangeLogFields(priority: 1))])
        bench.api.change("dora@example.org", in: .work) { $0.priority = 2 }
        var opened = false
        bench.driver.onStart = { opened = true }

        #expect(bench.driver.openInterruptedAction())
        let interrupted = try #require(await bench.shown())

        #expect(opened)
        #expect(interrupted.entry.action == .changePriorities)
        let frames = InterruptedWording.frames(of: interrupted)
        #expect(frames.now == ["d…@example.org and w…@example.com alternating"])
        #expect(frames.before == ["w…@example.com, then d…@example.org"])
        #expect(interrupted.canRestore)
        #expect(
            InterruptedWording.sentence(of: interrupted, in: interruptedRegion)
                == "CPA Quotas closed at 11:58 while changing Claude priorities in Work. Nothing else was written since.")
        // A app leu os pools e não escreveu nada.
        #expect(bench.api.listingReads(of: .work) > 0)
        #expect(bench.writes.isEmpty)
    }

    @Test("Uma desativação a meio mostra a conta desativada agora e ativa antes")
    func disabling() async throws {
        let bench = InterruptedBench()
        try await bench.intent(.disable, [("walter@example.com", ChangeLogFields(disabled: true))])
        bench.api.change("walter@example.com", in: .work) { $0.disabled = true }

        bench.driver.openInterruptedAction()
        let interrupted = try #require(await bench.shown())

        let frames = InterruptedWording.frames(of: interrupted)
        #expect(frames.now == ["Claude · w…@example.com · Disabled"])
        #expect(frames.before == ["Claude · w…@example.com · Active"])
        #expect(interrupted.canRestore)
        #expect(
            InterruptedWording.sentence(of: interrupted, in: interruptedRegion)
                == "CPA Quotas closed at 11:58 while disabling Claude · w…@example.com in Work. Nothing else was written since.")
        #expect(bench.writes.isEmpty)
    }

    @Test("Uma reativação a meio mostra a conta ativa agora e desativada antes")
    func enabling() async throws {
        var pools = DriverBench.pools
        pools[.work] = [FakeCredential("walter@example.com", disabled: true, priority: 2), FakeCredential("dora@example.org")]
        let bench = InterruptedBench(pools)
        try await bench.intent(.enable, [("walter@example.com", ChangeLogFields(disabled: false))])
        bench.api.change("walter@example.com", in: .work) { $0.disabled = false }

        bench.driver.openInterruptedAction()
        let interrupted = try #require(await bench.shown())

        let frames = InterruptedWording.frames(of: interrupted)
        #expect(frames.now == ["Claude · w…@example.com · Active"])
        #expect(frames.before == ["Claude · w…@example.com · Disabled"])
        #expect(interrupted.canRestore)
        #expect(
            InterruptedWording.sentence(of: interrupted, in: interruptedRegion)
                == "CPA Quotas closed at 11:58 while enabling Claude · w…@example.com in Work. Nothing else was written since.")
        #expect(bench.writes.isEmpty)
    }

    @Test("Um registo só com desfechos não abre nada, nem lê os pools")
    func onlyOutcomes() async throws {
        let bench = InterruptedBench()
        var done = try await bench.intent(.disable, [("walter@example.com", ChangeLogFields(disabled: true))])
        try bench.log.recordOutcome(ChangeLogOutcome(.done, at: bench.bench.clock.now), of: done.id)
        done = try await bench.intent(.changePriorities, [("dora@example.org", ChangeLogFields(priority: 2))])
        try bench.log.recordOutcome(ChangeLogOutcome(.restored, at: bench.bench.clock.now), of: done.id)
        var opened = false
        bench.driver.onStart = { opened = true }

        #expect(!bench.driver.openInterruptedAction())
        await settle()

        #expect(bench.driver.phase == nil)
        #expect(!opened)
        #expect(bench.api.requests.isEmpty)
    }

    @Test("Uma reautenticação nunca conta como ação interrompida")
    func reauthenticationIsNeverInterrupted() async throws {
        let bench = InterruptedBench()
        // Mesmo sem desfecho, que uma reautenticação nunca deixa: regista-o só no fim.
        try await bench.intent(.reauthenticate, [("walter@example.com", ChangeLogFields())])

        #expect(!bench.driver.openInterruptedAction())
        await settle()

        #expect(bench.driver.phase == nil)
        #expect(bench.api.requests.isEmpty)
    }

    @Test("Com várias intenções sem desfecho, só a mais recente se oferece; as outras fecham-se sem tocar no pool")
    func theMostRecentIntent() async throws {
        let bench = InterruptedBench()
        let oldest = try await bench.intent(.disable, [("dora@example.org", ChangeLogFields(disabled: true))], minutesAgo: 90)
        let older = try await bench.intent(
            .changePriorities, [("walter@example.com", ChangeLogFields(priority: 3))], minutesAgo: 60)
        let latest = try await bench.intent(.disable, [("walter@example.com", ChangeLogFields(disabled: true))])
        // As duas mais antigas chegaram ao pool: o «Before the action» delas
        // desfaria a mais recente.
        bench.api.change("dora@example.org", in: .work) { $0.disabled = true }
        bench.api.change("walter@example.com", in: .work) { $0.priority = 3 }
        bench.api.change("walter@example.com", in: .work) { $0.disabled = true }

        bench.driver.openInterruptedAction()
        let interrupted = try #require(await bench.shown())

        #expect(interrupted.entry.id == latest.id)
        // As mais antigas ficam com um desfecho que diz que foram ultrapassadas,
        // pela ordem do registo, e nada se escreveu no pool.
        #expect(bench.log.events.suffix(2) == [.outcome(.superseded, of: oldest.id), .outcome(.superseded, of: older.id)])
        #expect(bench.writes.isEmpty)
        #expect(bench.api.credential("dora@example.org", in: .work)?.disabled == true)
        #expect(bench.api.credential("walter@example.com", in: .work)?.priority == 3)

        // Com a mais recente aceite, o arranque seguinte não volta a nenhuma.
        bench.driver.keepAsIs()
        await eventually("a janela fecha") { bench.driver.phase == nil }
        #expect(!bench.reopened().driver.openInterruptedAction())
        #expect(bench.writes.isEmpty)
    }

    @Test("Uma intenção antiga noutro pool fica sem desfecho e abre no arranque seguinte, sem escritas")
    func anOlderIntentInAnotherPoolOpensNextLaunch() async throws {
        let bench = InterruptedBench()
        let studio = try await bench.intent(
            .disable, [("kim@example.org", ChangeLogFields(disabled: true))], in: .studio, minutesAgo: 120)
        let personal = try await bench.intent(
            .disable, [("ana@example.com", ChangeLogFields(disabled: true))], in: .personal, minutesAgo: 90)
        let olderInWork = try await bench.intent(
            .changePriorities, [("walter@example.com", ChangeLogFields(priority: 3))], minutesAgo: 60)
        let latest = try await bench.intent(.disable, [("walter@example.com", ChangeLogFields(disabled: true))])
        bench.api.change("ana@example.com", in: .personal) { $0.disabled = true }
        bench.api.change("walter@example.com", in: .work) { $0.disabled = true }

        bench.driver.openInterruptedAction()
        #expect(try #require(await bench.shown()).entry.id == latest.id)
        // Só a mais antiga do mesmo pool se fecha; as dos outros pools ficam sem desfecho.
        #expect(bench.log.events.compactMap(Self.outcome) == [.init(.superseded, olderInWork.id)])

        // Cada arranque seguinte abre a mais recente das que sobram, uma de cada vez.
        bench.driver.keepAsIs()
        await eventually("a janela fecha") { bench.driver.phase == nil }
        let second = bench.reopened()
        #expect(second.driver.openInterruptedAction())
        #expect(try #require(await second.shown()).entry.id == personal.id)
        #expect(bench.log.outcomes == [.superseded, .kept])

        second.driver.keepAsIs()
        await eventually("a janela fecha") { second.driver.phase == nil }
        let third = bench.reopened()
        #expect(third.driver.openInterruptedAction())
        #expect(try #require(await third.shown()).entry.id == studio.id)
        third.driver.keepAsIs()
        await eventually("a janela fecha") { third.driver.phase == nil }

        #expect(!bench.reopened().driver.openInterruptedAction())
        #expect(bench.writes.isEmpty)
        #expect(bench.api.actionRequests.isEmpty)
    }

    private struct Outcome: Equatable {
        let result: ChangeLogOutcome.Result
        let id: UUID
        init(_ result: ChangeLogOutcome.Result, _ id: UUID) {
            self.result = result
            self.id = id
        }
    }

    private static func outcome(_ event: FakeChangeLog.Event) -> Outcome? {
        if case .outcome(let result, let id) = event { Outcome(result, id) } else { nil }
    }

    @Test("As mais antigas fecham-se mesmo com o pool alvo sem resposta, e a mais recente fica por rever")
    func olderIntentsCloseWhenTheTargetDoesNotAnswer() async throws {
        let bench = InterruptedBench()
        let older = try await bench.intent(.disable, [("dora@example.org", ChangeLogFields(disabled: true))], minutesAgo: 60)
        let latest = try await bench.intent(.disable, [("walter@example.com", ChangeLogFields(disabled: true))])
        bench.api.setUnreachable(.work)

        bench.driver.openInterruptedAction()
        let notRead = try #require(await bench.shownNotRead())

        #expect(notRead.entry.id == latest.id)
        #expect(bench.log.events.last == .outcome(.superseded, of: older.id))
        bench.driver.close()
        let next = bench.reopened()
        bench.api.setUnreachable(.work, false)
        #expect(next.driver.openInterruptedAction())
        #expect(try #require(await next.shown()).entry.id == latest.id)
        #expect(bench.writes.isEmpty)
    }

    @Test("Com o pool alvo sem resposta, a janela diz que houve uma ação interrompida e a ação fica por rever")
    func targetUnreachable() async throws {
        let bench = InterruptedBench()
        let entry = try await bench.intent(.disable, [("walter@example.com", ChangeLogFields(disabled: true))])
        bench.api.setUnreachable(.work)

        #expect(bench.driver.openInterruptedAction())
        let notRead = try #require(await bench.shownNotRead())

        #expect(notRead.entry.id == entry.id)
        #expect(notRead.stop == .targetUnreachable(.work))
        #expect(bench.driver.phase?.isRunning == false)
        #expect(
            InterruptedWording.sentence(of: notRead.entry, readAt: notRead.readAt, in: interruptedRegion)
                == "CPA Quotas closed at 11:58 while disabling Claude · w…@example.com in Work. Nothing else was written since.")
        #expect(InterruptedWording.body(of: notRead, noAccess: { _, _ in ("", "") }) == "Work did not answer. Nothing was written.")
        // «Done» fecha a janela sem desfecho no registo.
        var closed = false
        bench.driver.onClose = { closed = true }
        bench.driver.close()
        #expect(bench.driver.phase == nil)
        #expect(closed)
        #expect(bench.log.outcomes.isEmpty)
        #expect(bench.writes.isEmpty)
        // O arranque seguinte volta a perguntar.
        bench.api.setUnreachable(.work, false)
        let next = bench.reopened()
        #expect(next.driver.openInterruptedAction())
        #expect(try #require(await next.shown()).entry.id == entry.id)
    }

    @Test("Com o pool alvo sem acesso, a janela diz que houve uma ação interrompida, com o corpo dessa razão")
    func targetNoAccess() async throws {
        let bench = InterruptedBench()
        try await bench.intent(.disable, [("walter@example.com", ChangeLogFields(disabled: true))])
        bench.bench.keychain.store(nil, for: .work)
        let workRequests = bench.api.requests.count { $0.pool == .work }

        bench.driver.openInterruptedAction()
        let notRead = try #require(await bench.shownNotRead())

        #expect(notRead.stop == .targetNoAccess(.work, .noKey))
        #expect(
            InterruptedWording.body(of: notRead, noAccess: { _, _ in ("No access · no key", "Store the key.") })
                == "Store the key. Nothing was written.")
        bench.driver.close()
        #expect(bench.driver.phase == nil)
        #expect(bench.log.outcomes.isEmpty)
        // Sem chave, nenhum pedido chega ao Work.
        #expect(bench.api.requests.count { $0.pool == .work } == workRequests)
    }

    @Test("Com o pool alvo lido só em parte, a janela diz que houve uma ação interrompida e a ação fica por rever")
    func targetPartlyRead() async throws {
        let bench = InterruptedBench()
        try await bench.intent(.disable, [("walter@example.com", ChangeLogFields(disabled: true))])
        // A conta da Dora deixa de se conseguir ler: o pool responde em parte.
        bench.api.change("dora@example.org", in: .work) { $0.email = "" }

        bench.driver.openInterruptedAction()
        let notRead = try #require(await bench.shownNotRead())

        #expect(notRead.stop == .unavailable(.pool(.incomplete), in: .work))
        #expect(InterruptedWording.body(of: notRead, noAccess: { _, _ in ("", "") }) == "Work incomplete. Nothing was written.")
        bench.driver.close()
        #expect(bench.log.outcomes.isEmpty)
        #expect(bench.writes.isEmpty)
    }

    @Test("Uma conta de estado desconhecido no pool alvo não trava a ação interrompida")
    func unknownStateDoesNotBlock() async throws {
        let bench = DriverBench()
        let transport = UnknownStateTransport(api: bench.api, emails: ["dora@example.org"])
        let reader = ManagementReader(transport: transport, keychain: bench.keychain)
        let driver = ActionDriver(
            store: StateStore(reader: reader, clock: bench.clock),
            seams: ActionSeams(reader: reader, clock: bench.clock, changeLog: bench.log, listener: nil))
        try bench.log.record(
            ChangeLogEntry(
                id: UUID(), time: bench.clock.now, pool: .work, provider: .claude, action: .disable,
                accounts: [ChangeLogAccount(try await bench.account(), after: ChangeLogFields(disabled: true))]))
        bench.api.change("walter@example.com", in: .work) { $0.disabled = true }

        driver.openInterruptedAction()
        await eventually("a janela mostra a ação interrompida") {
            if case .interrupted = driver.phase { true } else { false }
        }

        guard case .interrupted(let interrupted) = driver.phase else { return }
        #expect(interrupted.now.accounts.contains { $0.state == .unknown })
        #expect(interrupted.canRestore)
    }

    @Test("Um registo que não se consegue ler ao arrancar não abre nada, nem lê os pools")
    func unreadableLog() async throws {
        let bench = DriverBench()
        let driver = ActionDriver(
            store: bench.store,
            seams: ActionSeams(reader: bench.reader, clock: bench.clock, changeLog: UnreadableChangeLog(), listener: nil))
        var opened = false
        driver.onStart = { opened = true }

        #expect(!driver.openInterruptedAction())
        await settle()

        #expect(driver.phase == nil)
        #expect(!opened)
        #expect(bench.api.requests.isEmpty)
    }

    @Test("Com uma ação já aberta, o arranque não abre outra")
    func notOverAnAction() async throws {
        let bench = InterruptedBench()
        try await bench.intent(.disable, [("walter@example.com", ChangeLogFields(disabled: true))])
        bench.driver.start(.disable, on: try await bench.bench.account("dora@example.org"))
        _ = await bench.bench.confirmation()

        #expect(!bench.driver.openInterruptedAction())
        #expect(bench.interrupted == nil)
    }
}

/// Um registo de alterações que está em disco e não se consegue ler.
private struct UnreadableChangeLog: ChangeLog {
    func record(_ entry: ChangeLogEntry) throws { throw ChangeLogError.unreadable }
    func recordOutcome(_ outcome: ChangeLogOutcome, of id: ChangeLogEntry.ID) throws {
        throw ChangeLogError.unreadable
    }
    func entries() throws -> [ChangeLogEntry] { throw ChangeLogError.unreadable }
}
