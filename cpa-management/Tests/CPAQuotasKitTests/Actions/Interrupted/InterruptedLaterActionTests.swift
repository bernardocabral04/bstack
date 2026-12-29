import Foundation
import Testing

@testable import CPAQuotasKit

// Uma ação interrompida com uma ação posterior no mesmo pool (ask 32): ao
// arrancar, fecha-se no registo de alterações sem mexer no pool, porque o
// «Before the action» dela desfaria a posterior.

@MainActor
@Suite("A ação interrompida com uma ação posterior no mesmo pool")
struct InterruptedLaterActionTests {
    @Test("Uma intenção antiga do Personal fica aberta, e uma desativação posterior no Personal fecha-a no arranque seguinte")
    func aLaterDisableClosesTheOlderIntent() async throws {
        let bench = InterruptedBench()
        let personal = try await bench.intent(
            .changePriorities, [("ana@example.com", ChangeLogFields(priority: 3))], in: .personal, minutesAgo: 90)
        let work = try await bench.intent(.disable, [("walter@example.com", ChangeLogFields(disabled: true))])

        // O primeiro arranque oferece a do Work e deixa a do Personal aberta (ask 27).
        bench.driver.openInterruptedAction()
        #expect(try #require(await bench.shown()).entry.id == work.id)
        bench.driver.keepAsIs()
        await eventually("a janela fecha") { bench.driver.phase == nil }
        #expect(try bench.log.entries().first { $0.id == personal.id }?.outcome == nil)

        // Uma desativação no Personal acaba bem.
        bench.driver.start(.disable, on: try await bench.bench.account("ana@example.com", in: .personal))
        await bench.bench.confirmation()?.confirm()
        await bench.bench.end()
        #expect(bench.log.outcomes.last == .done)
        #expect(bench.api.credential("ana@example.com", in: .personal)?.disabled == true)
        let writes = bench.writes

        // O arranque seguinte fecha a do Personal e não abre nada.
        let next = bench.reopened()
        #expect(!next.driver.openInterruptedAction())
        await settle()
        #expect(next.driver.phase == nil)
        #expect(bench.log.events.last == .outcome(.superseded, of: personal.id))
        #expect(bench.writes == writes)
        #expect(bench.api.credential("ana@example.com", in: .personal)?.disabled == true)

        // Nem no outro a seguir.
        #expect(!bench.reopened().driver.openInterruptedAction())
        #expect(bench.writes == writes)
    }

    @Test("Uma reautenticação posterior no mesmo pool conta como ação posterior")
    func aLaterReauthentication() async throws {
        let bench = InterruptedBench()
        let personal = try await bench.intent(
            .disable, [("ana@example.com", ChangeLogFields(disabled: true))], in: .personal, minutesAgo: 90)
        try bench.log.record(try await finished(.reauthenticate, on: "ana@example.com", in: .personal, bench, .done))

        #expect(!bench.driver.openInterruptedAction())
        await settle()

        #expect(bench.driver.phase == nil)
        #expect(bench.log.events.last == .outcome(.superseded, of: personal.id))
        #expect(bench.api.requests.isEmpty)
    }

    @Test("Uma ação posterior com outro desfecho, ou noutro pool, decide só pelo pool")
    func onlyTheSamePoolCounts() async throws {
        let bench = InterruptedBench()
        let studio = try await bench.intent(
            .disable, [("kim@example.org", ChangeLogFields(disabled: true))], in: .studio, minutesAgo: 120)
        let personal = try await bench.intent(
            .disable, [("ana@example.com", ChangeLogFields(disabled: true))], in: .personal, minutesAgo: 90)
        // Uma ação no Personal que se repôs, e uma no Work que acabou bem: a do
        // Work não fecha nenhuma das interrompidas.
        try bench.log.record(try await finished(.disable, on: "ana@example.com", in: .personal, bench, .restored))
        try bench.log.record(try await finished(.disable, on: "walter@example.com", in: .work, bench, .done))

        // A mais recente das interrompidas está ultrapassada: oferece-se a seguinte.
        #expect(bench.driver.openInterruptedAction())
        #expect(try #require(await bench.shown()).entry.id == studio.id)
        #expect(bench.log.events.compactMap(Self.outcome) == [.init(.superseded, personal.id)])
        #expect(bench.writes.isEmpty)
    }

    @Test("Um desfecho que não fique escrito deixa a intenção para o arranque seguinte, sem a oferecer")
    func anUnsavedOutcomeWaitsForTheNextLaunch() async throws {
        let bench = InterruptedBench()
        let personal = try await bench.intent(
            .disable, [("ana@example.com", ChangeLogFields(disabled: true))], in: .personal, minutesAgo: 90)
        try bench.log.record(try await finished(.disable, on: "ana@example.com", in: .personal, bench, .done))
        let refusing = OutcomeRefusingLog(log: bench.log)
        let driver = ActionDriver(
            store: bench.bench.store,
            seams: ActionSeams(reader: bench.bench.reader, clock: bench.bench.clock, changeLog: refusing, listener: nil))

        // A ultrapassada nunca se oferece, mesmo sem o desfecho no registo.
        #expect(!driver.openInterruptedAction())
        await settle()
        #expect(driver.phase == nil)
        #expect(try bench.log.entries().first { $0.id == personal.id }?.outcome == nil)

        // O arranque seguinte volta a tentá-lo.
        #expect(!bench.reopened().driver.openInterruptedAction())
        #expect(bench.log.events.last == .outcome(.superseded, of: personal.id))
        #expect(bench.api.requests.isEmpty)
    }

    /// Uma ação já acabada, como o condutor a deixa no registo.
    private func finished(
        _ action: ChangeLogAction, on email: String, in pool: Pool, _ bench: InterruptedBench,
        _ result: ChangeLogOutcome.Result
    ) async throws -> ChangeLogEntry {
        let after = action == .reauthenticate ? ChangeLogFields() : ChangeLogFields(disabled: true)
        return ChangeLogEntry(
            id: UUID(), time: bench.bench.clock.now.addingTimeInterval(-30), pool: pool, provider: .claude,
            action: action, accounts: [ChangeLogAccount(try await bench.bench.account(email, in: pool), after: after)],
            outcome: ChangeLogOutcome(result, at: bench.bench.clock.now.addingTimeInterval(-29)))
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
}

/// O registo falso que lê como o do banco e não consegue escrever desfechos.
private struct OutcomeRefusingLog: ChangeLog {
    let log: FakeChangeLog

    func record(_ entry: ChangeLogEntry) throws { try log.record(entry) }
    func recordOutcome(_ outcome: ChangeLogOutcome, of id: ChangeLogEntry.ID) throws {
        throw CocoaError(.fileWriteNoPermission)
    }
    func entries() throws -> [ChangeLogEntry] { try log.entries() }
}
