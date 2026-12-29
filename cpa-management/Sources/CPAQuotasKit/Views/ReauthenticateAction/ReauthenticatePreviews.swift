import SwiftUI

// Os previews de reautenticar, um por estado da janela, com dados fictícios:
// nenhum vem de um pool, nenhum botão altera nada e nenhum abre o browser.

@MainActor
private enum PreviewData {
    static let rita = Account(
        pool: .work, provider: .codex, id: CredentialID("codex-r"), credentialName: CredentialName("codex-r"),
        identityHash: AccountHash(hex: "codex-r"), maskedAddress: "r…@example.org", state: .tokenExpired, priority: 3,
        modelPauses: [], windows: [])

    static let returned = "http://localhost:1455/auth/callback?code=preview&state=preview"

    /// O ecrã antes de o pool confirmar a conta.
    static func starting() -> ReauthenticateModel {
        ReauthenticateModel(account: rita)
    }

    /// A espera, com o tempo que falta.
    static func waiting(secondsLeft: Int = 292, occupiedPort: Int? = nil, pasted: String = "") -> ReauthenticateModel {
        let model = ReauthenticateModel(account: rita)
        model.browserOpened(
            secondsLeft: secondsLeft, occupiedPort: occupiedPort, isReturn: { $0.absoluteString == returned })
        model.pastedAddress = pasted
        return model
    }

    static func verifying() -> ReauthenticateModel {
        let model = waiting(secondsLeft: 241)
        model.verifying()
        return model
    }

    static func listing(_ pool: Pool, _ accounts: [Account] = []) -> PoolListing {
        PoolListing(pool: pool, version: nil, accounts: accounts, unreadableAccountCount: 0)
    }

    static let before: [Pool: PoolRead] = [
        .personal: .read(listing(.personal)), .work: .read(listing(.work, [rita])),
        .studio: .read(listing(.studio)),
    ]

    /// A releitura depois do início de sessão. Um pool que vem em `unread`
    /// ficou por ler; um que vem em `changed` ganhou uma conta.
    static func comparison(unread: [Pool] = [], changed: [Pool] = []) -> PoolsComparison {
        var after = before
        for pool in unread { after[pool] = .unreachable(.timedOut) }
        for pool in changed {
            let joined = Account(
                pool: pool, provider: .claude, id: CredentialID("claude-n"), credentialName: CredentialName("claude-n"),
                identityHash: AccountHash(hex: "claude-n"), maskedAddress: "n…@example.com", state: .active, priority: 0,
                modelPauses: [], windows: [])
            after[pool] = .read(listing(pool, (before[pool]?.listing?.accounts ?? []) + [joined]))
        }
        return PoolsComparison(target: .work, requested: [], before: before, after: after)
    }

    /// Um resultado de um início de sessão aceite, como o lugar o escreve.
    static func reauthenticated(_ comparison: PoolsComparison, lastState: AccountState? = .active) -> ActionResult {
        let otherPools = ActionWording.otherPools(
            ChangeOutcome(
                kind: .done, unchangedPools: comparison.unchangedPools, changedPools: comparison.changedPools,
                unverifiedPools: comparison.notReadBefore + comparison.notReadAfter,
                lastReading: listing(.work, [rita])))
        return ReauthenticateWording.reauthenticated(rita, comparison, lastState: lastState, otherPools: otherPools)
    }
}

private struct PhasePreview: View {
    let phase: ActionPhase

    var body: some View {
        ActionWindowPhase(phase: phase, onClose: {}, onReview: {}, onTryAgain: {})
    }
}

#Preview("Reauthenticate · before starting") {
    PhasePreview(phase: .slot(.reauthenticate, PreviewData.starting()))
}

#Preview("Reauthenticate · waiting for sign-in") {
    PhasePreview(phase: .slot(.reauthenticate, PreviewData.waiting()))
}

#Preview("Reauthenticate · port in use") {
    PhasePreview(phase: .slot(.reauthenticate, PreviewData.waiting(occupiedPort: 1455)))
}

#Preview("Reauthenticate · port in use, address pasted") {
    PhasePreview(phase: .slot(.reauthenticate, PreviewData.waiting(occupiedPort: 1455, pasted: PreviewData.returned)))
}

#Preview("Reauthenticate · verifying") {
    PhasePreview(phase: .slot(.reauthenticate, PreviewData.verifying()))
}

#Preview("Reauthenticate · done") {
    PhasePreview(phase: .result(PreviewData.reauthenticated(PreviewData.comparison())))
}

#Preview("Reauthenticate · done, a pool not read") {
    PhasePreview(phase: .result(PreviewData.reauthenticated(PreviewData.comparison(unread: [.studio]))))
}

#Preview("Reauthenticate · signed in, another pool changed") {
    PhasePreview(phase: .result(PreviewData.reauthenticated(PreviewData.comparison(changed: [.personal]))))
}

#Preview("Reauthenticate · signed in, the pool not read afterwards") {
    PhasePreview(phase: .result(PreviewData.reauthenticated(PreviewData.comparison(unread: [.work]))))
}

#Preview("Reauthenticate · signed in, the pool changed") {
    PhasePreview(phase: .result(PreviewData.reauthenticated(PreviewData.comparison(changed: [.work]))))
}

#Preview("Reauthenticate · signed in, the account still cannot serve") {
    PhasePreview(phase: .result(PreviewData.reauthenticated(PreviewData.comparison(), lastState: .tokenExpired)))
}

#Preview("Reauthenticate · wrong account") {
    PhasePreview(phase: .result(ReauthenticateWording.wrongAccount(PreviewData.rita, target: .asRequested)))
}

#Preview("Reauthenticate · wrong account, the pool not read afterwards") {
    PhasePreview(phase: .result(ReauthenticateWording.wrongAccount(PreviewData.rita, target: .notRead)))
}

#Preview("Reauthenticate · wrong account, the pool changed") {
    PhasePreview(phase: .result(ReauthenticateWording.wrongAccount(PreviewData.rita, target: .other)))
}

#Preview("Reauthenticate · timed out") {
    PhasePreview(phase: .result(ReauthenticateWording.timedOut))
}

#Preview("Reauthenticate · the pool did not confirm the account") {
    PhasePreview(phase: .result(ReauthenticateWording.notConfirmed(PreviewData.rita)))
}

#Preview("Reauthenticate · nothing to reauthenticate") {
    PhasePreview(phase: .result(ReauthenticateWording.nothingToReauthenticate(PreviewData.rita)))
}

#Preview("Reauthenticate · could not reauthenticate") {
    PhasePreview(phase: .result(ReauthenticateWording.failed(PreviewData.rita)))
}

#Preview("Reauthenticate · unavailable below the minimum version") {
    PhasePreview(
        phase: .stopped(.unavailable(.account(.requiresVersion(Provider.claude.minimumReauthenticationVersion)), in: .work)))
}
