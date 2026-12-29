import SwiftUI

// Os previews da janela da ação, um por fase, com dados fictícios: nenhum vem
// de um pool, e nenhum botão altera nada.

private enum PreviewData {
    static func account(_ address: String, state: AccountState = .active, priority: Int = 0) -> Account {
        let name = "claude-\(address)"
        return Account(
            pool: .work, provider: .claude, id: CredentialID(name), credentialName: CredentialName(name),
            identityHash: AccountHash(hex: name), maskedAddress: address, state: state, priority: priority,
            modelPauses: [], windows: [])
    }

    static let walter = account("w…@example.com")

    static func outcome(
        _ kind: ChangeOutcome.Kind, unchanged: [Pool] = [.personal, .studio], changed: [Pool] = [],
        unverified: [Pool] = []
    ) -> ChangeOutcome {
        ChangeOutcome(
            kind: kind, unchangedPools: unchanged, changedPools: changed, unverifiedPools: unverified,
            lastReading: PoolListing(pool: .work, version: nil, accounts: [walter], unreadableAccountCount: 0))
    }

    /// Um resultado como o de uma ação o escreveria: o título é dela, o resto é comum.
    static func result(_ title: String, _ body: String, _ outcome: ChangeOutcome) -> ActionResult {
        ActionResult(mark: ActionWording.mark(of: outcome.kind), title: title, body: body)
    }

    static let steps = ActionSteps(
        title: "Disable Claude · w…@example.com in Work?",
        steps: [
            ActionStep(.targetUnchanged(.work), isDone: true), ActionStep(.writing("Disabling…"), isDone: true),
            ActionStep(.verifying),
        ])

    static let restoringSteps = ActionSteps(
        title: "Disable Claude · w…@example.com in Work?",
        steps: [
            ActionStep(.targetUnchanged(.work), isDone: true), ActionStep(.writing("Disabling…"), isDone: true),
            ActionStep(.verifying, isDone: true), ActionStep(.restoring),
        ])

    static let changed = ChangedSinceConfirmed(
        pool: .work,
        changes: [
            .state(account("d…@example.org", state: .disabled), was: .active),
            .left(account("k…@example.org")),
        ])
}

private struct PhasePreview: View {
    let phase: ActionPhase

    var body: some View {
        ActionWindowPhase(phase: phase, onClose: {}, onReview: {}, onTryAgain: {})
    }
}

#Preview("Action window · reading the pool") {
    PhasePreview(phase: .reading(.work))
}

#Preview("Action window · confirmation (the action's own screen)") {
    // O ecrã da confirmação é do lugar de cada ação: aqui, a disposição que ele preenche.
    ActionWindowLayout(title: "Disable Claude · w…@example.com in Work?") {
        Text("Claude · d…@example.org stays active (41%). Sessions in progress move to it. Personal and Studio are not affected.")
        if let unread = ActionWording.unreadPools([.studio]) {
            Text(unread)
        }
    } buttons: {
        ActionButton(role: .cancel, title: ActionWording.cancel) {}
        ActionButton(title: "Disable") {}
    }
    .environment(\.defaultActionButtonRole, .cancel)
}

#Preview("Action window · steps") {
    PhasePreview(phase: .steps(PreviewData.steps))
}

#Preview("Action window · steps, restoring") {
    PhasePreview(phase: .steps(PreviewData.restoringSteps))
}

#Preview("Action window · changed since confirmed") {
    PhasePreview(phase: .changed(PreviewData.changed))
}

#Preview("Action window · done and verified") {
    let outcome = PreviewData.outcome(.done)
    PhasePreview(
        phase: .result(
            PreviewData.result(
                "Disabled Claude · w…@example.com in Work",
                "Verified: Work changed. \(ActionWording.otherPools(outcome))", outcome)))
}

#Preview("Action window · done, a pool not read") {
    let outcome = PreviewData.outcome(.done, unchanged: [.personal], unverified: [.studio])
    PhasePreview(
        phase: .result(
            PreviewData.result(
                "Disabled Claude · w…@example.com in Work",
                "Verified: Work changed. \(ActionWording.otherPools(outcome))", outcome)))
}

#Preview("Action window · not done") {
    let outcome = PreviewData.outcome(.notApplied)
    PhasePreview(
        phase: .result(
            PreviewData.result(
                "Could not disable Claude · w…@example.com in Work",
                ActionWording.notConfirmed(outcome, in: .work), outcome)))
}

#Preview("Action window · restored") {
    let outcome = PreviewData.outcome(.restored)
    PhasePreview(
        phase: .result(
            PreviewData.result(
                "Could not disable Claude · w…@example.com in Work",
                ActionWording.notConfirmed(outcome, in: .work), outcome)))
}

#Preview("Action window · restored, another pool changed") {
    let outcome = PreviewData.outcome(.restored, unchanged: [.studio], changed: [.personal])
    PhasePreview(
        phase: .result(
            PreviewData.result(
                "Could not disable Claude · w…@example.com in Work",
                ActionWording.notConfirmed(outcome, in: .work), outcome)))
}

#Preview("Action window · could not restore") {
    let outcome = PreviewData.outcome(.notRestored)
    PhasePreview(
        phase: .result(
            PreviewData.result(
                "Could not restore Claude · w…@example.com in Work",
                "\(ActionWording.notConfirmed(outcome, in: .work)) Last read: the account is disabled in Work. \(ActionWording.otherPools(outcome))",
                outcome)))
}

#Preview("Action window · result with Try Again") {
    PhasePreview(
        phase: .result(
            ActionResult(
                mark: .notDone, title: "Sign-in timed out",
                body: "No sign-in arrived in 5 minutes. The account is as it was.", offersTryAgain: true)))
}

#Preview("Action window · pool unreachable at the gesture") {
    PhasePreview(phase: .stopped(.targetUnreachable(.work)))
}

#Preview("Action window · pool without access at the gesture") {
    PhasePreview(phase: .stopped(.targetNoAccess(.work, .keyRejected)))
}

#Preview("Action window · account not found") {
    PhasePreview(phase: .stopped(.accountNotFound(PreviewData.walter)))
}

#Preview("Action window · unavailable at the gesture") {
    PhasePreview(phase: .stopped(.unavailable(.pool(.incomplete), in: .work)))
}

#Preview("Action window · change log not saved") {
    PhasePreview(phase: .stopped(.changeLogNotSaved(.work)))
}
