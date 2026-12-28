import SwiftUI

// Os previews das contas e das janelas, um por estado, com dados fictícios:
// nenhum vem de um pool.

private enum PreviewData {
    /// Quarta-feira, 16 de dezembro de 2026, 17:58 UTC.
    static let now = Date(timeIntervalSince1970: 1_797_443_880)

    private static let minute: TimeInterval = 60
    private static let hour: TimeInterval = 3600
    private static let day: TimeInterval = 86400

    static func window(
        _ name: String, kind: QuotaWindow.Kind = .general, duration: TimeInterval?, remaining: Double,
        observedAgo: TimeInterval = 5 * minute, resetIn: TimeInterval
    ) -> QuotaWindow {
        QuotaWindow(
            name: name, kind: kind, duration: duration, reset: now.addingTimeInterval(resetIn),
            reading: Reading(remainingPercent: remaining, observedAt: now.addingTimeInterval(-observedAgo)))
    }

    static func fiveHours(_ remaining: Double, resetIn: TimeInterval = 2 * hour, observedAgo: TimeInterval = 5 * minute)
        -> QuotaWindow
    {
        window("5h", duration: 5 * hour, remaining: remaining, observedAgo: observedAgo, resetIn: resetIn)
    }

    static func sevenDays(_ remaining: Double, resetIn: TimeInterval = 2 * day, observedAgo: TimeInterval = 5 * minute)
        -> QuotaWindow
    {
        window("7d", duration: 7 * day, remaining: remaining, observedAgo: observedAgo, resetIn: resetIn)
    }

    static func account(
        _ address: String, provider: Provider = .claude, state: AccountState = .active,
        sharedWith: [Pool] = [], pauses: [ModelPause] = [], windows: [QuotaWindow] = []
    ) -> ShownAccount {
        let name = "\(provider.name.lowercased())-\(address)"
        let account = Account(
            pool: .personal, provider: provider, id: CredentialID(name), credentialName: CredentialName(name),
            identityHash: AccountHash(hex: name), maskedAddress: address, state: state, priority: 0,
            modelPauses: pauses, windows: windows)
        return ShownAccount(account: account, sharedWith: sharedWith, windows: account.shownWindows(at: now))
    }

    /// Folga, atenção, crítica e esgotada, a janela por modelo e uma de nome
    /// desconhecido, e a reposição nas suas três formas.
    static let windowLevels = [
        account(
            "a…@example.com",
            windows: [
                fiveHours(62, resetIn: 42 * minute), sevenDays(44),
                window("7d_oi", kind: .perModel, duration: 7 * day, remaining: 75, resetIn: 2 * day),
            ]),
        account("b…@example.org", windows: [fiveHours(18), sevenDays(4)]),
        account("c…@example.com", windows: [fiveHours(0, resetIn: 25 * minute), sevenDays(0.4)]),
        account(
            "d…@example.org", provider: .codex,
            windows: [sevenDays(91), window("Monthly", kind: .unknown, duration: 30 * day, remaining: 88, resetIn: 6 * day)]
        ),
    ]

    /// Cada estado de uma conta que não pode servir, e a conta sem medição.
    static let accountStates = [
        account("e…@example.com", state: .tokenExpired, windows: [fiveHours(12, observedAgo: 3 * hour), sevenDays(66, observedAgo: 3 * hour)]),
        account("f…@example.org", state: .needsReauthentication),
        account("g…@example.com", state: .unavailable),
        account("h…@example.org", state: .error),
        account("i…@example.com", state: .disabled, windows: [sevenDays(70, observedAgo: 26 * hour)]),
        account("j…@example.org", state: .unknown),
        account("k…@example.com"),
    ]

    /// A conta partilhada, com a marca ao lado e na linha de baixo, e a pausa por modelo.
    static let marksAndNotes = [
        account("l…@example.com", provider: .codex, sharedWith: [.work], windows: [sevenDays(45)]),
        account("m…@departamento-de-engenharia.test", sharedWith: [.work, .studio], windows: [sevenDays(29)]),
        account(
            "n…@example.org",
            pauses: [ModelPause(model: "claude-opus-5", until: now.addingTimeInterval(90 * minute), httpStatus: 429)],
            windows: [sevenDays(72)]),
    ]
}

private struct AccountsPreview: View {
    let accounts: [ShownAccount]

    var body: some View {
        VStack(spacing: 0) {
            ForEach(accounts, id: \.account.identityHash) { account in
                AccountSection(account: account, now: PreviewData.now, cascade: CascadeLine(index: 0, count: 1))
            }
        }
        .frame(width: Measure.panelWidth)
    }
}

#Preview("Windows · headroom, attention, critical, exhausted") {
    AccountsPreview(accounts: PreviewData.windowLevels)
}

#Preview("Accounts that cannot serve · click a row for its last readings") {
    AccountsPreview(accounts: PreviewData.accountStates)
}

#Preview("Shared account and model pause") {
    AccountsPreview(accounts: PreviewData.marksAndNotes)
}

#Preview("Account menu · hover a row, or right-click it") {
    AccountsPreview(accounts: PreviewData.accountStates)
        // Com dados fictícios: os comandos aparecem apagados e nenhum faz nada.
        .environment(
            \.accountActions,
            AccountActions(
                offer: { account in
                    let listing = PoolListing(
                        pool: account.pool, version: nil, accounts: PreviewData.accountStates.map(\.account),
                        unreadableAccountCount: 0)
                    let state = RefreshState(
                        pools: [account.pool: PoolState(status: .read, lastReading: listing, lastReadAt: PreviewData.now)])
                    return AccountMenuOffer(state.commands(for: account), mode: .sampleData)
                },
                start: { _, _ in }))
}
