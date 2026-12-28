import SwiftUI

// Os previews de desativar e reativar, com dados fictícios: a confirmação com e
// sem aviso destacado, a de reativar, os resultados, e a conta que já está como
// o gesto pedia. Nenhum vem de um pool, e nenhum botão altera nada.

private enum PreviewData {
    /// A hora a que as confirmações se mostram.
    static let now = Date(timeIntervalSince1970: 1_797_422_400)

    static func account(
        _ address: String, provider: Provider = .claude, in pool: Pool = .work, state: AccountState = .active,
        left: Double? = nil, priority: Int = 1
    ) -> Account {
        let name = "\(provider.name.lowercased())-\(address)"
        let windows =
            left.map {
                [
                    QuotaWindow(
                        name: "7d", kind: .general, duration: QuotaWindow.sevenDays,
                        reset: now.addingTimeInterval(3 * 86400),
                        reading: Reading(remainingPercent: $0, observedAt: now.addingTimeInterval(-300)))
                ]
            } ?? []
        return Account(
            pool: pool, provider: provider, id: CredentialID(name), credentialName: CredentialName(name),
            identityHash: AccountHash(hex: name), maskedAddress: address, state: state, priority: priority,
            modelPauses: [], windows: windows)
    }

    static func listing(_ pool: Pool, _ accounts: [Account]) -> PoolListing {
        PoolListing(pool: pool, version: nil, accounts: accounts, unreadableAccountCount: 0)
    }

    static let walter = account("w…@example.com", left: 80, priority: 2)
    static let carla = account("c…@example.com", provider: .codex)
    static let kim = account("k…@example.org", in: .studio, state: .disabled)

    /// Desativar com uma companheira ativa: sem aviso destacado.
    static let disable = DisableConfirmation(
        .disable, for: walter,
        among: [
            listing(.personal, [account("a…@example.com", in: .personal)]),
            listing(.work, [walter, account("d…@example.org", left: 41)]),
            listing(.studio, [kim]),
        ], unreadPools: [], at: now)

    /// Desativar a última conta Codex que podia servir, partilhada com o
    /// Personal, com o Studio por ler: com aviso destacado.
    static let disableTheLastOne = DisableConfirmation(
        .disable, for: carla,
        among: [
            listing(.personal, [account("c…@example.com", provider: .codex, in: .personal)]),
            listing(.work, [carla, account("r…@example.org", provider: .codex, state: .tokenExpired)]),
        ], unreadPools: [.studio], at: now)

    static let enable = DisableConfirmation(
        .enable, for: kim, among: [listing(.studio, [kim])], unreadPools: [], at: now)

    static func outcome(_ kind: ChangeOutcome.Kind, unverified: [Pool] = []) -> ChangeOutcome {
        ChangeOutcome(
            kind: kind, unchangedPools: [.personal, .studio].filter { !unverified.contains($0) },
            changedPools: [], unverifiedPools: unverified,
            lastReading: listing(.work, [account("w…@example.com", state: .disabled)]))
    }
}

private struct ConfirmationPreview: View {
    let confirmation: DisableConfirmation

    var body: some View {
        ActionWindowPhase(
            phase: .slot(confirmation.command, DisableConfirmationModel(confirmation)), onClose: {}, onReview: {},
            onTryAgain: {})
    }
}

private struct ResultPreview: View {
    let result: ActionResult

    var body: some View {
        ActionWindowPhase(phase: .result(result), onClose: {}, onReview: {}, onTryAgain: {})
    }
}

#Preview("Disable · confirmation") {
    ConfirmationPreview(confirmation: PreviewData.disable)
}

#Preview("Disable · confirmation with the prominent warning") {
    ConfirmationPreview(confirmation: PreviewData.disableTheLastOne)
}

#Preview("Enable · confirmation") {
    ConfirmationPreview(confirmation: PreviewData.enable)
}

#Preview("Disable · done and verified") {
    ResultPreview(result: DisableWording.result(of: .disable, on: PreviewData.walter, PreviewData.outcome(.done)))
}

#Preview("Disable · done, a pool not read") {
    ResultPreview(
        result: DisableWording.result(
            of: .disable, on: PreviewData.walter, PreviewData.outcome(.done, unverified: [.studio])))
}

#Preview("Enable · done and verified") {
    ResultPreview(
        result: DisableWording.result(
            of: .enable, on: PreviewData.kim,
            ChangeOutcome(
                kind: .done, unchangedPools: [.personal, .work], changedPools: [], unverifiedPools: [],
                lastReading: PreviewData.listing(.studio, [PreviewData.account("k…@example.org", in: .studio)]))
        ))
}

#Preview("Disable · not done") {
    ResultPreview(result: DisableWording.result(of: .disable, on: PreviewData.walter, PreviewData.outcome(.notApplied)))
}

#Preview("Disable · restored") {
    ResultPreview(result: DisableWording.result(of: .disable, on: PreviewData.walter, PreviewData.outcome(.restored)))
}

#Preview("Disable · could not restore") {
    ResultPreview(result: DisableWording.result(of: .disable, on: PreviewData.walter, PreviewData.outcome(.notRestored)))
}

#Preview("Enable · nothing to enable") {
    // Na leitura do gesto, a conta já está ativa.
    ResultPreview(
        result: DisableWording.nothingToChange(.enable, on: PreviewData.account("k…@example.org", in: .studio)))
}

#Preview("Disable · nothing to disable") {
    // Na leitura do gesto, a conta já está desativada.
    ResultPreview(
        result: DisableWording.nothingToChange(.disable, on: PreviewData.account("w…@example.com", state: .disabled)))
}
