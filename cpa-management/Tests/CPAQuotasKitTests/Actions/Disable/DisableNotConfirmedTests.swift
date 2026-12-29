import Foundation
import Testing

@testable import CPAQuotasKit

// Desativar e reativar quando a alteração não se confirma e a app não pode
// dizer «Nothing changed.» (ask 29, ADR 0003): outra conta do mesmo provider
// mudou no pool alvo durante a escrita, ou a reposição foi escrita e o pool
// alvo não respondeu à leitura depois dela. Com o falso da API de gestão.

@MainActor
@Suite("Desativar e reativar: a alteração não confirmada")
struct DisableNotConfirmedTests {
    /// No Studio, a Kim está desativada e o Lou ativo: reativar a Kim tem
    /// outra conta Claude ao lado.
    private static let pools: [Pool: [FakeCredential]] = {
        var pools = DisableBench.pools
        pools[.studio] = [
            DisableBench.credential("kim@example.org", disabled: true),
            DisableBench.credential("lou@example.org"),
        ]
        return pools
    }()

    struct Case: Sendable, CustomTestStringConvertible {
        let command: AccountCommand
        let email: String
        let pool: Pool
        /// A outra conta Claude do pool alvo, que outra mão muda durante a escrita.
        let other: String
        /// Essa conta, como a janela a diz.
        let otherShown: String
        let title: String
        let target: String

        var testDescription: String { command == .disable ? "desativar" : "reativar" }
    }

    nonisolated static let cases = [
        Case(
            command: .disable, email: "walter@example.com", pool: .work, other: "dora@example.org",
            otherShown: "Claude · d…@example.org", title: "disable Claude · w…@example.com in Work", target: "Claude · w…@example.com in Work"),
        Case(
            command: .enable, email: "kim@example.org", pool: .studio, other: "lou@example.org",
            otherShown: "Claude · l…@example.org", title: "enable Claude · k…@example.org in Studio", target: "Claude · k…@example.org in Studio"),
    ]

    private func run(_ test: Case, bench: DisableBench) async throws -> ActionResult {
        let confirmation = try await bench.confirmation(test.command, on: test.email, in: test.pool)
        confirmation.confirm()
        return try await bench.result()
    }

    @Test("Uma escrita recusada com outra conta do provider mudada diz essa conta, e não «Nothing changed.»", arguments: cases)
    func refusedWithAnotherAccountChanged(_ test: Case) async throws {
        let bench = DisableBench(Self.pools)
        bench.api.nextWrites(.refuse(status: 500))
        bench.api.before({ $0.method == .patch }) { $0.change(test.other, in: test.pool) { $0.priority = 5 } }

        let result = try await run(test, bench: bench)

        #expect(bench.writes.count == 1)
        #expect(result.mark == .notDone)
        #expect(result.title == "Could not \(test.title)")
        #expect(
            result.body
                == "\(test.pool.name) did not confirm the change. \(test.otherShown) changed during the action.")
        #expect(bench.log.outcomes == [.notApplied])
    }

    @Test("Uma escrita reposta com outra conta do provider mudada diz essa conta, e não «Nothing changed.»", arguments: cases)
    func restoredWithAnotherAccountChanged(_ test: Case) async throws {
        let bench = DisableBench(Self.pools)
        // A escrita é aplicada, e a outra conta muda: a alteração não se
        // confirma, e repõe-se a conta do gesto.
        bench.api.before({ $0.method == .patch }) { $0.change(test.other, in: test.pool) { $0.priority = 5 } }

        let result = try await run(test, bench: bench)

        #expect(bench.writes.count == 2)
        #expect(bench.api.credential(test.email, in: test.pool)?.disabled == (test.command == .enable))
        #expect(result.mark == .notDone)
        #expect(result.title == "Could not \(test.title)")
        #expect(
            result.body
                == "\(test.pool.name) did not confirm the change. The previous state was restored and verified. \(test.otherShown) changed during the action."
        )
        #expect(bench.log.outcomes == [.restored])
    }

    @Test("A reposição escrita com o pool alvo por ler depois dela diz que não se verificou", arguments: cases)
    func restoreWrittenAndTargetNotReadAfter(_ test: Case) async throws {
        let bench = DisableBench(Self.pools)
        // A escrita é aplicada e a outra conta muda: a app repõe, e o pool alvo
        // não responde à leitura que se segue à reposição.
        bench.api.before({ $0.method == .patch }) { api in
            api.change(test.other, in: test.pool) { $0.priority = 5 }
            api.before({ $0.method == .patch }) { api in
                api.before({ $0.isListing && $0.pool == test.pool }) { $0.setUnreachable(test.pool) }
            }
        }

        let result = try await run(test, bench: bench)

        #expect(bench.writes.count == 2)
        #expect(result.mark == .notDone)
        #expect(result.title == "Could not verify \(test.target)")
        #expect(
            result.body
                == "\(test.pool.name) did not confirm the change. The previous state was written back, and \(test.pool.name) did not answer afterwards: not verified."
        )
        #expect(bench.log.outcomes == [.notVerified])
    }
}
