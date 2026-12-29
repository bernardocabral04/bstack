import Foundation

/// Os textos de desativar e reativar uma conta: a confirmação, o passo da
/// escrita e o resultado. Escrevem-se como o ADR 0012 os escreve; os comuns às
/// três ações são de `ActionWording`.
///
/// É o único sítio destes textos, que estão na tabela «Vocabulário» do ADR 0003.
public enum DisableWording {
    // MARK: - A confirmação

    /// «Disable Claude · w…@example.com in Work?» ou «Enable Claude · k…@example.org in Studio?».
    public static func confirmationTitle(_ command: AccountCommand, on account: Account) -> String {
        "\(confirmTitle(command)) \(ActionWording.account(account)) in \(account.pool.name)?"
    }

    /// O botão que aplica: «Disable» ou «Enable».
    public static func confirmTitle(_ command: AccountCommand) -> String {
        command == .enable ? "Enable" : "Disable"
    }

    /// O impacto de reativar: «Studio starts routing Claude requests to it again.».
    static func enableImpact(on account: Account) -> String {
        "\(account.pool.name) starts routing \(account.provider.name) requests to it again."
    }

    /// O impacto de desativar: as outras contas do provider no pool, as que
    /// continuam ativas com a quota restante e as que não podem servir, para
    /// onde passam as sessões em curso, e que os outros pools não são afetados.
    /// - Parameters:
    ///   - serving: as outras contas que podem servir, com a quota restante da
    ///     janela geral de 7 dias; `nil` quando não têm número.
    ///   - sharedIn: os outros pools onde a conta também existe.
    static func disableImpact(
        on account: Account, serving: [(account: Account, remaining: Double?)], cannotServe: [Account],
        sharedIn: [Pool]
    ) -> String {
        var sentences: [String] = []
        for (other, remaining) in serving {
            let quota = remaining.map(CompactNumber.percent) ?? "No reading"
            sentences.append("\(ActionWording.account(other)) stays active (\(quota)).")
        }
        if !serving.isEmpty {
            sentences.append("Sessions in progress move to \(serving.count == 1 ? "it" : "them").")
        }
        for other in cannotServe {
            sentences.append("\(ActionWording.account(other)) cannot serve (\(ActionWording.state(other.state))).")
        }
        sentences.append(notAffected(Pool.allCases.filter { $0 != account.pool }, sharedIn: sharedIn))
        return sentences.joined(separator: " ")
    }

    /// «Personal and Studio are not affected.», com os pools onde a conta
    /// também existe ditos assim: «…, where this account also exists, …».
    private static func notAffected(_ pools: [Pool], sharedIn: [Pool]) -> String {
        guard !pools.isEmpty else { return "No other pools are configured." }
        let verb = pools.count == 1 ? "is" : "are"
        let also = ", where this account also exists,"
        let shared = ActionWording.list(pools.filter(sharedIn.contains))
        let rest = ActionWording.list(pools.filter { !sharedIn.contains($0) })
        if shared.isEmpty { return "\(rest) \(verb) not affected." }
        if rest.isEmpty { return "\(shared)\(also) \(verb) not affected." }
        return "\(shared)\(also) and \(rest) \(verb) not affected."
    }

    /// O aviso destacado: «No Codex account will be able to serve in Work. Codex requests to Work will fail.».
    static func warning(_ provider: Provider, in pool: Pool) -> String {
        "No \(provider.name) account will be able to serve in \(pool.name). "
            + "\(provider.name) requests to \(pool.name) will fail."
    }

    // MARK: - Os passos

    /// O passo da escrita: «Disabling…» ou «Enabling…».
    public static func writingStep(_ command: AccountCommand) -> String {
        command == .enable ? "Enabling…" : "Disabling…"
    }

    // MARK: - O resultado

    /// O resultado de desativar ou de reativar, pelo que a alteração deu.
    /// - Parameter account: a conta alvo, como a confirmação a mostrou.
    public static func result(of command: AccountCommand, on account: Account, _ outcome: ChangeOutcome)
        -> ActionResult
    {
        let target = "\(ActionWording.account(account)) in \(account.pool.name)"
        let pool = account.pool
        let mark = ActionWording.mark(of: outcome.kind)
        switch outcome.kind {
        case .done:
            let verb = command == .enable ? "Enabled" : "Disabled"
            return ActionResult(
                mark: mark, title: "\(verb) \(target)",
                body: joined("Verified: \(pool.name) changed.", ActionWording.otherPools(outcome)))
        case .notApplied, .restored:
            return ActionResult(
                mark: mark, title: "Could not \(verb(command)) \(target)",
                body: joined(ActionWording.notConfirmed(outcome, in: pool), unverified(outcome)))
        case .leftAsIs:
            let left = outcome.leftAsIs.map {
                ActionWording.leftAsIs($0, lastRead: lastRead(of: $0, in: outcome.lastReading))
            }
            return ActionResult(
                mark: mark, title: "Could not \(verb(command)) \(target)",
                body: joined(
                    [ActionWording.notConfirmed(outcome, in: pool)] + left
                        + [ActionWording.changedPools(outcome), unverified(outcome)]))
        case .mayStillBeApplied:
            return ActionResult(
                mark: mark, title: "Could not \(verb(command)) \(target)",
                body: joined(
                    ActionWording.notConfirmed(outcome, in: pool), stateRead(of: account, in: outcome.lastReading),
                    ActionWording.mayStillBeApplied, ActionWording.changedPools(outcome), unverified(outcome)))
        case .notVerified:
            return ActionResult(
                mark: mark, title: "Could not verify \(target)",
                body: joined(
                    ActionWording.notConfirmed(outcome, in: pool), ActionWording.changedPools(outcome),
                    unverified(outcome)))
        case .notRestored:
            return ActionResult(
                mark: mark, title: "Could not restore \(target)",
                body: joined(
                    ActionWording.notConfirmed(outcome, in: pool), lastRead(of: account, in: outcome.lastReading),
                    ActionWording.otherPools(outcome)))
        }
    }

    /// A conta já estava como o gesto pedia, na leitura do gesto ou depois de
    /// «Review»: «Nothing to enable» · «Claude · k…@example.org in Studio
    /// is already enabled. Nothing changed.», ou o espelho de desativar.
    public static func nothingToChange(_ command: AccountCommand, on account: Account) -> ActionResult {
        let enables = command == .enable
        return ActionResult(
            mark: .notDone, title: enables ? "Nothing to enable" : "Nothing to disable",
            body:
                "\(ActionWording.account(account)) in \(account.pool.name) is already \(enables ? "enabled" : "disabled"). Nothing changed."
        )
    }

    /// «disable» ou «enable», no título de uma ação que não se fez.
    private static func verb(_ command: AccountCommand) -> String {
        command == .enable ? "enable" : "disable"
    }

    /// O estado da conta na última leitura, depois de uma escrita sem resposta
    /// que a deixou como estava (ADR 0021, ask 28): «Last read: the account is
    /// active.», «… disabled.» ao reativar, ou «… enabled.» numa conta que não
    /// estava ativa.
    private static func stateRead(of account: Account, in listing: PoolListing) -> String {
        let credentials = listing.accounts.filter { $0.credentialName == account.credentialName }
        let state = credentials.count == 1 ? credentials[0].state : account.state
        let word =
            switch state {
            case .active: "active"
            case .disabled: "disabled"
            case .tokenExpired, .needsReauthentication, .unavailable, .error, .unknown: "enabled"
            }
        return "Last read: the account is \(word)."
    }

    /// Em que estado ficou a conta na última leitura: «Last read: the account is disabled in Work.».
    private static func lastRead(of account: Account, in listing: PoolListing) -> String {
        let credentials = listing.accounts.filter { $0.credentialName == account.credentialName }
        // Sem uma só credencial no pool, a conta já não tem alvo.
        if credentials.isEmpty { return "\(ActionWording.account(account)) is no longer in \(account.pool.name)." }
        if credentials.count > 1 { return "\(AccountUnavailability.duplicateAccount.text(in: account.pool) ?? "")." }
        let state = credentials[0].state == .disabled ? "disabled" : "enabled"
        return "Last read: the account is \(state) in \(account.pool.name)."
    }

    /// Os outros pools que ficaram por verificar. Vazio quando foram todos verificados.
    private static func unverified(_ outcome: ChangeOutcome) -> String {
        ActionWording.unverifiedPools(outcome)
    }

    private static func joined(_ sentences: String...) -> String {
        joined(sentences)
    }

    private static func joined(_ sentences: [String]) -> String {
        sentences.filter { !$0.isEmpty }.joined(separator: " ")
    }
}
