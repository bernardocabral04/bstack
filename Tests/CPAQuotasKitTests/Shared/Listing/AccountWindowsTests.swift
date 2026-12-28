import Foundation
import Testing

import CPAQuotasKit

@Suite("A conta com outras janelas")
struct AccountWindowsTests {
    @Test("troca só as janelas: o resto da conta fica como estava")
    func replacesOnlyTheWindows() {
        let now = Date(timeIntervalSince1970: 1_797_443_880)
        let window = QuotaWindow(
            name: "7d", kind: .general, duration: 7 * 86400, reset: now.addingTimeInterval(86400),
            reading: Reading(remainingPercent: 40, observedAt: now))
        let account = Account(
            pool: .work,
            provider: .codex,
            id: CredentialID("codex-ana@example.com"),
            credentialName: CredentialName("codex-ana@example.com"),
            identityHash: AccountHash(hex: "b1e5ac7cd304d9e7d88698e38b51881f2c2485f79f763c469014a525b4d03b3b"),
            maskedAddress: "a…@example.com",
            state: .disabled,
            priority: 3,
            modelPauses: [ModelPause(model: "gpt-5", until: now, httpStatus: 429)],
            windows: []
        )

        let replaced = account.withWindows([window])

        #expect(replaced.windows == [window])
        #expect(
            replaced
                == Account(
                    pool: account.pool, provider: account.provider, id: account.id,
                    credentialName: account.credentialName, identityHash: account.identityHash,
                    maskedAddress: account.maskedAddress, state: account.state, priority: account.priority,
                    modelPauses: account.modelPauses, windows: [window]))
    }
}
