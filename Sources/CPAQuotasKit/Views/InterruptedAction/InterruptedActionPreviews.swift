import SwiftUI

// Os previews da ação interrompida, com dados fictícios: nenhum vem de um pool
// nem do registo de alterações, e nenhum botão altera nada.

private enum PreviewData {
    static func account(
        _ address: String, pool: Pool = .personal, state: AccountState = .active, priority: Int
    ) -> Account {
        let name = "claude-\(address)"
        return Account(
            pool: pool, provider: .claude, id: CredentialID(name), credentialName: CredentialName(name),
            identityHash: AccountHash(hex: name), maskedAddress: address, state: state, priority: priority,
            modelPauses: [], windows: [])
    }

    /// 17:58, hoje.
    static let closedAt = Calendar.current.date(bySettingHour: 17, minute: 58, second: 0, of: .now) ?? .now

    /// A troca de duas contas Claude no Personal, a meio: a Mia já subiu e a Ana
    /// ainda não desceu, e as duas alternam.
    static let priorities: InterruptedAction = {
        let ana = account("a…@example.com", priority: 2)
        let mia = account("m…@example.org", priority: 1)
        let entry = ChangeLogEntry(
            id: UUID(), time: closedAt, pool: .personal, provider: .claude, action: .changePriorities,
            accounts: [
                ChangeLogAccount(mia, after: ChangeLogFields(priority: 2)),
                ChangeLogAccount(ana, after: ChangeLogFields(priority: 1)),
            ])
        let now = PoolListing(
            pool: .personal, version: nil, accounts: [ana, account("m…@example.org", priority: 2)],
            unreadableAccountCount: 0)
        return InterruptedAction(entry, now: now, readAt: closedAt.addingTimeInterval(120))
    }()

    /// A mesma troca, com a app fechada antes de a primeira escrita chegar ao
    /// pool: não há nada a repor.
    static let nothingToRestore: InterruptedAction = {
        let ana = account("a…@example.com", priority: 2)
        let mia = account("m…@example.org", priority: 1)
        let entry = ChangeLogEntry(
            id: UUID(), time: closedAt, pool: .personal, provider: .claude, action: .changePriorities,
            accounts: [ChangeLogAccount(mia, after: ChangeLogFields(priority: 2))])
        let now = PoolListing(pool: .personal, version: nil, accounts: [ana, mia], unreadableAccountCount: 0)
        return InterruptedAction(entry, now: now, readAt: closedAt.addingTimeInterval(120))
    }()

    /// Uma reativação do Walter no Work, a meio, com a Dora desativada: repor
    /// desativa a única conta Claude que pode servir.
    static let enableWithoutServing: InterruptedAction = {
        let walter = account("w…@example.com", pool: .work, state: .disabled, priority: 2)
        let dora = account("d…@example.org", pool: .work, state: .disabled, priority: 1)
        let entry = ChangeLogEntry(
            id: UUID(), time: closedAt, pool: .work, provider: .claude, action: .enable,
            accounts: [ChangeLogAccount(walter, after: ChangeLogFields(disabled: false))])
        let now = PoolListing(
            pool: .work, version: nil, accounts: [account("w…@example.com", pool: .work, priority: 2), dora],
            unreadableAccountCount: 0)
        return InterruptedAction(entry, now: now, readAt: closedAt.addingTimeInterval(120))
    }()

    /// A mesma desativação do Walter no Work, com o Work sem resposta ao arrancar.
    static let targetUnreachable: InterruptedActionNotRead = {
        let walter = account("w…@example.com", pool: .work, priority: 2)
        let entry = ChangeLogEntry(
            id: UUID(), time: closedAt, pool: .work, provider: .claude, action: .disable,
            accounts: [ChangeLogAccount(walter, after: ChangeLogFields(disabled: true))])
        return InterruptedActionNotRead(entry, stop: .targetUnreachable(.work), readAt: closedAt.addingTimeInterval(120))
    }()

    /// A mesma desativação, com o Work lido só em parte ao arrancar.
    static let targetIncomplete = InterruptedActionNotRead(
        targetUnreachable.entry, stop: .unavailable(.pool(.incomplete), in: .work), readAt: targetUnreachable.readAt)
}

#Preview("Interrupted action · the two frames") {
    ActionWindowPhase(phase: .interrupted(PreviewData.priorities), onClose: {}, onReview: {}, onTryAgain: {})
}

#Preview("Interrupted action · nothing to restore") {
    ActionWindowPhase(phase: .interrupted(PreviewData.nothingToRestore), onClose: {}, onReview: {}, onTryAgain: {})
}

#Preview("Interrupted action · restoring disables the last account") {
    ActionWindowPhase(phase: .interrupted(PreviewData.enableWithoutServing), onClose: {}, onReview: {}, onTryAgain: {})
}

#Preview("Interrupted action · the target pool does not answer") {
    ActionWindowPhase(
        phase: .interruptedNotRead(PreviewData.targetUnreachable), onClose: {}, onReview: {}, onTryAgain: {})
}

#Preview("Interrupted action · the target pool is partly read") {
    ActionWindowPhase(
        phase: .interruptedNotRead(PreviewData.targetIncomplete), onClose: {}, onReview: {}, onTryAgain: {})
}
