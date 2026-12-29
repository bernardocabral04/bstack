import Foundation
import Testing

@testable import CPAQuotasKit

// Os textos da ação interrompida, como o ADR 0012 os escreve.

@Suite("Os textos da ação interrompida")
struct InterruptedWordingTests {
    private static func account(_ address: String, priority: Int, pool: Pool = .personal) -> Account {
        let name = "claude-\(address)"
        return Account(
            pool: pool, provider: .claude, id: CredentialID(name), credentialName: CredentialName(name),
            identityHash: AccountHash(hex: name), maskedAddress: address, state: .active, priority: priority,
            modelPauses: [], windows: [])
    }

    /// 17:58 em Londres, no inverno.
    private static let at1758 = Date(timeIntervalSince1970: 1_797_422_400 + 5 * 3600 + 58 * 60)

    @Test("A frase diz a hora, a ação, o provider e o pool")
    func sentence() {
        let ana = Self.account("a…@example.com", priority: 2)
        let mia = Self.account("m…@example.org", priority: 1)
        let entry = ChangeLogEntry(
            id: UUID(), time: Self.at1758, pool: .personal, provider: .claude, action: .changePriorities,
            accounts: [ChangeLogAccount(mia, after: ChangeLogFields(priority: 2))])
        let now = PoolListing(pool: .personal, version: nil, accounts: [ana, mia], unreadableAccountCount: 0)
        let interrupted = InterruptedAction(entry, now: now, readAt: Self.at1758.addingTimeInterval(60))

        #expect(
            InterruptedWording.sentence(of: interrupted, in: interruptedRegion)
                == "CPA Quotas closed at 17:58 while changing Claude priorities in Personal. Nothing else was written since.")
    }

    @Test("A reposição falhada e desfeita junta os pools que ficaram por ler")
    func notRestoredWithUnverifiedPools() {
        let walter = Self.account("w…@example.com", priority: 1, pool: .work)
        let listing = PoolListing(pool: .work, version: nil, accounts: [walter], unreadableAccountCount: 0)
        let outcome = ChangeOutcome(
            kind: .restored, unchangedPools: [.personal], changedPools: [], unverifiedPools: [.studio],
            lastReading: listing)

        let result = InterruptedWording.notRestored(.enable, on: walter, outcome)

        #expect(result.mark == .notDone)
        #expect(result.title == "Could not restore Claude · w…@example.com in Work")
        #expect(
            result.body
                == "Work did not confirm the change. The account is as CPA Quotas left it. Nothing changed. Studio was not read: not verified there.")
    }

    @Test("Os textos fixos da janela")
    func fixedTexts() {
        #expect(InterruptedWording.title == "An action was interrupted")
        #expect(InterruptedWording.now == "Now")
        #expect(InterruptedWording.before == "Before the action")
        #expect(InterruptedWording.keepAsIs == "Keep As Is")
        #expect(InterruptedWording.restore == "Restore Previous State")
    }
}
