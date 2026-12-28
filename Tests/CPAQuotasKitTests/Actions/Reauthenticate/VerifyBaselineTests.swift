import Foundation
import Testing

@testable import CPAQuotasKit

// A verificação de uma ação que não passa por `apply`: a releitura atualiza a
// ação, mas a base da comparação fica a de antes da ação.

@MainActor
@Suite("Reautenticar: a verificação pela releitura")
struct VerifyBaselineTests {
    @Test("Duas verificações comparam com a mesma leitura de antes da ação")
    func twoVerificationsShareTheBaseline() async throws {
        let bench = DriverBench()
        bench.driver.start(.reauthenticate, on: try await bench.account())
        _ = await bench.confirmation()
        let run = try #require(bench.slot.runs.first)
        let before = run.before

        bench.api.change("walter@example.com", in: .work) { $0.priority = 7 }
        let first = await run.verify()
        let second = await run.verify()

        #expect(first.target == .other)
        #expect(second.target == .other)
        #expect(!second.isConfirmed)
        #expect(run.before[.work]?.listing == before[.work]?.listing)
        // A ação conta com a conta e o pool alvo como a releitura os deu.
        #expect(run.account.priority == 7)
        #expect(run.listing.accounts.first { $0.credentialName == run.account.credentialName }?.priority == 7)
    }
}
