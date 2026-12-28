import SwiftUI

// Os previews de mudar prioridades: a lista das prioridades e os resultados,
// com dados fictícios. Nenhum vem de um pool, e nenhum botão altera nada.

private enum PreviewData {
    static func account(_ address: String, state: AccountState = .active, priority: Int) -> Account {
        let name = "claude-\(address)"
        return Account(
            pool: .personal, provider: .claude, id: CredentialID(name), credentialName: CredentialName(name),
            identityHash: AccountHash(hex: name), maskedAddress: address, state: state, priority: priority,
            modelPauses: [], windows: [])
    }

    static func listing(_ accounts: [Account]) -> PoolListing {
        PoolListing(pool: .personal, version: nil, accounts: accounts, unreadableAccountCount: 0)
    }

    static let two = listing([account("a…@example.com", priority: 2), account("m…@example.org", priority: 1)])

    static let three = listing([
        account("a…@example.com", priority: 3), account("b…@example.org", priority: 3),
        account("m…@example.org", state: .tokenExpired, priority: 1),
    ])

    static func result(
        _ kind: ChangeOutcome.Kind, _ listing: PoolListing, unchanged: [Pool] = [.work, .studio],
        unverified: [Pool] = []
    ) -> ActionResult {
        PrioritiesWording.result(
            of: ChangeOutcome(
                kind: kind, unchangedPools: unchanged, changedPools: [], unverifiedPools: unverified,
                lastReading: listing),
            for: .claude, in: .personal)
    }

    static let swapped = listing([account("m…@example.org", priority: 2), account("a…@example.com", priority: 1)])
}

private struct PhasePreview: View {
    let phase: ActionPhase

    var body: some View {
        ActionWindowPhase(phase: phase, onClose: {}, onReview: {}, onTryAgain: {})
    }
}

#Preview("Priorities · the order of now") {
    PhasePreview(phase: .slot(.changePriorities, PrioritiesList(PreviewData.two, provider: .claude)))
}

#Preview("Priorities · alternating, and an account that cannot serve") {
    PhasePreview(phase: .slot(.changePriorities, PrioritiesList(PreviewData.three, provider: .claude)))
}

#Preview("Priorities · a new order") {
    let list = PrioritiesList(PreviewData.three, provider: .claude)
    list.moveUp(2)
    list.toggleJoint(0)
    return PhasePreview(phase: .slot(.changePriorities, list))
}

#Preview("Priorities · steps") {
    PhasePreview(
        phase: .steps(
            ActionSteps(
                title: PrioritiesWording.title(of: .claude, in: .personal),
                steps: [
                    ActionStep(.targetUnchanged(.personal, since: .prioritiesList), isDone: true),
                    ActionStep(.writing(PrioritiesWording.writingStep)),
                ])))
}

#Preview("Priorities · changed") {
    PhasePreview(phase: .result(PreviewData.result(.done, PreviewData.swapped)))
}

#Preview("Priorities · changed, alternating") {
    PhasePreview(phase: .result(PreviewData.result(.done, PreviewData.three)))
}

#Preview("Priorities · changed, a pool not read") {
    PhasePreview(
        phase: .result(PreviewData.result(.done, PreviewData.swapped, unchanged: [.work], unverified: [.studio])))
}

#Preview("Priorities · failed and restored") {
    PhasePreview(phase: .result(PreviewData.result(.restored, PreviewData.two)))
}

#Preview("Priorities · restoring failed") {
    PhasePreview(phase: .result(PreviewData.result(.notRestored, PreviewData.swapped)))
}

#Preview("Priorities · only one account left") {
    PhasePreview(phase: .result(PrioritiesWording.onlyOneAccount(of: .claude, in: .personal)))
}
