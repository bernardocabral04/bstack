import SwiftUI

// Os previews do menu da conta, um por caso de indisponibilidade, com dados
// fictícios: nenhum vem de um pool, e nenhum comando faz nada.

private enum PreviewData {
    /// Quarta-feira, 16 de dezembro de 2026, 17:58 UTC.
    static let now = Date(timeIntervalSince1970: 1_797_443_880)

    static let allCommands: Set<AccountCommand> = [.reauthenticate, .disable, .enable, .changePriorities]

    static func account(_ address: String, provider: Provider = .claude, state: AccountState = .active) -> Account {
        let name = "\(provider.name.lowercased())-\(address)"
        return Account(
            pool: .work, provider: provider, id: CredentialID(name), credentialName: CredentialName(name),
            identityHash: AccountHash(hex: name), maskedAddress: address, state: state, priority: 0,
            modelPauses: [], windows: [])
    }

    static let active = account("w…@example.com")
    static let other = account("d…@example.org")
    static let disabled = account("k…@example.org", state: .disabled)
    static let expired = account("r…@example.org", state: .tokenExpired)

    /// O que o menu oferece à conta, com o Work lido como se diz.
    static func offer(
        for account: Account,
        among accounts: [Account],
        version: CPAVersion? = CPAVersion(major: 8, minor: 1, patch: 27),
        unreadable: Int = 0,
        as status: PoolReadStatus = .read,
        mode: AccountMenuOffer.Mode = .live(offered: allCommands)
    ) -> AccountMenuOffer {
        let listing = PoolListing(pool: .work, version: version, accounts: accounts, unreadableAccountCount: unreadable)
        let state = RefreshState(pools: [.work: PoolState(status: status, lastReading: listing, lastReadAt: now)])
        return AccountMenuOffer(state.commands(for: account), mode: mode)
    }
}

/// O menu aberto a partir de um botão, como o da linha de uma conta.
private struct AccountMenuPreview: View {
    let offer: AccountMenuOffer

    var body: some View {
        Menu {
            AccountMenuItems(offer: offer) { _ in }
        } label: {
            Symbol.accountMenu.spokenImage
        }
        .menuStyle(.borderlessButton)
        .menuIndicator(.hidden)
        .fixedSize()
        .padding()
    }
}

#Preview("Account menu · active account") {
    AccountMenuPreview(offer: PreviewData.offer(for: PreviewData.active, among: [PreviewData.active, PreviewData.other]))
}

#Preview("Account menu · disabled account") {
    AccountMenuPreview(
        offer: PreviewData.offer(for: PreviewData.disabled, among: [PreviewData.disabled, PreviewData.other]))
}

#Preview("Account menu · account to reauthenticate") {
    AccountMenuPreview(
        offer: PreviewData.offer(for: PreviewData.expired, among: [PreviewData.expired, PreviewData.other]))
}

#Preview("Account menu · single account of its provider") {
    AccountMenuPreview(offer: PreviewData.offer(for: PreviewData.active, among: [PreviewData.active]))
}

#Preview("Account menu · reauthenticate requires a newer version") {
    AccountMenuPreview(
        offer: PreviewData.offer(
            for: PreviewData.expired, among: [PreviewData.expired, PreviewData.other],
            version: CPAVersion(major: 8, minor: 0, patch: 50)))
}

#Preview("Account menu · duplicate account") {
    AccountMenuPreview(
        offer: PreviewData.offer(
            for: PreviewData.active, among: [PreviewData.active, PreviewData.active, PreviewData.other]))
}

#Preview("Account menu · pool unreachable") {
    AccountMenuPreview(
        offer: PreviewData.offer(
            for: PreviewData.active, among: [PreviewData.active, PreviewData.other], as: .unreachable))
}

#Preview("Account menu · pool incomplete") {
    AccountMenuPreview(
        offer: PreviewData.offer(
            for: PreviewData.active, among: [PreviewData.active, PreviewData.other], unreadable: 1, as: .partial))
}

#Preview("Account menu · unknown CLIProxyAPI version") {
    AccountMenuPreview(
        offer: PreviewData.offer(for: PreviewData.active, among: [PreviewData.active, PreviewData.other], version: nil))
}

#Preview("Account menu · sample data") {
    AccountMenuPreview(
        offer: PreviewData.offer(
            for: PreviewData.expired, among: [PreviewData.expired, PreviewData.other], mode: .sampleData))
}
