/// Os textos de mudar prioridades: a lista das prioridades, os passos e o
/// resultado. Os comuns às três ações são de `ActionWording`.
///
/// É o único sítio destes textos, que estão na tabela «Vocabulário» do ADR 0003.
/// O que o VoiceOver lê no lugar das setas é de `Symbol`.
public enum PrioritiesWording {
    // MARK: - A lista das prioridades

    /// O título do ecrã e dos passos: «Change Claude priorities in Personal».
    public static func title(of provider: Provider, in pool: Pool) -> String {
        "Change \(provider.name) priorities in \(pool.name)"
    }

    public static let help = "The pool prefers the account on top. Accounts that alternate share requests."

    /// A junta entre duas contas seguidas.
    public static func joint(_ joint: PrioritiesList.Joint) -> String {
        switch joint {
        case .then: "then"
        case .alternatesWith: "alternates with"
        }
    }

    /// Uma conta da lista: o endereço mascarado, e o estado quando não pode servir.
    public static func account(_ account: Account) -> String {
        account.state == .active
            ? account.maskedAddress : "\(account.maskedAddress) · \(ActionWording.state(account.state))"
    }

    public static let change = "Change Priorities"

    // MARK: - Os passos

    public static let writingStep = "Changing priorities…"

    // MARK: - O resultado

    /// O resultado de uma mudança de prioridades. Não oferece nada depois de uma
    /// mudança que correu bem: volta-se atrás mudando de novo.
    public static func result(of outcome: ChangeOutcome, for provider: Provider, in pool: Pool) -> ActionResult {
        let mark = ActionWording.mark(of: outcome.kind)
        let order = order(of: provider, in: outcome.lastReading)
        let others = ActionWording.otherPools(outcome)
        switch outcome.kind {
        case .done:
            return ActionResult(
                mark: mark, title: "Changed \(provider.name) priorities in \(pool.name)",
                body: sentences(
                    "Verified: the order in \(pool.name) is now \(order).", others,
                    "Sessions in progress stay on the account they are on."))
        case .notApplied, .restored:
            return ActionResult(
                mark: mark, title: "Could not change \(provider.name) priorities in \(pool.name)",
                body: ActionWording.notConfirmed(outcome, in: pool))
        case .leftAsIs:
            let left = outcome.leftAsIs.map {
                ActionWording.leftAsIs($0, lastRead: "Last read: priority \($0.priority).")
            }
            return ActionResult(
                mark: mark, title: "Could not change \(provider.name) priorities in \(pool.name)",
                body: sentences(
                    [ActionWording.notConfirmed(outcome, in: pool)] + left
                        + [ActionWording.changedPools(outcome), ActionWording.unverifiedPools(outcome)]))
        case .mayStillBeApplied:
            return ActionResult(
                mark: mark, title: "Could not change \(provider.name) priorities in \(pool.name)",
                body: sentences(
                    ActionWording.notConfirmed(outcome, in: pool), "Last read: the order in \(pool.name) is \(order).",
                    ActionWording.mayStillBeApplied, ActionWording.changedPools(outcome),
                    ActionWording.unverifiedPools(outcome)))
        case .notVerified:
            return ActionResult(
                mark: mark, title: "Could not verify \(provider.name) priorities in \(pool.name)",
                body: sentences(
                    ActionWording.notConfirmed(outcome, in: pool), ActionWording.changedPools(outcome),
                    ActionWording.unverifiedPools(outcome)))
        case .notRestored:
            return ActionResult(
                mark: mark, title: "Could not restore \(provider.name) priorities in \(pool.name)",
                body: sentences(
                    ActionWording.notConfirmed(outcome, in: pool), "Last read: the order in \(pool.name) is \(order).",
                    others))
        }
    }

    /// O que a janela diz quando a leitura do gesto mostra o provider com uma só
    /// conta no pool: não há ordem a escolher, e nada se escreve.
    public static func onlyOneAccount(of provider: Provider, in pool: Pool) -> ActionResult {
        ActionResult(
            mark: .notDone, title: "Nothing to reorder",
            body: "\(provider.name) has only one account in \(pool.name) now. Nothing changed.")
    }

    /// A ordem das contas do provider no pool, de cima para baixo: «m…@example.org,
    /// then a…@example.com», com as que alternam num só degrau, «a…@example.com and
    /// m…@example.org alternating». Diz qualquer ordem que o CPA aceita.
    public static func order(of provider: Provider, in listing: PoolListing) -> String {
        var steps: [[Account]] = []
        for account in listing.orderedAccounts(of: provider) {
            if let last = steps.last?.last, last.priority == account.priority {
                steps[steps.count - 1].append(account)
            } else {
                steps.append([account])
            }
        }
        return steps.map { step in
            let addresses = step.map(\.maskedAddress)
            guard let last = addresses.last, addresses.count > 1 else { return addresses.first ?? "" }
            return "\(addresses.dropLast().joined(separator: ", ")) and \(last) alternating"
        }
        .joined(separator: ", then ")
    }

    private static func sentences(_ parts: String...) -> String {
        sentences(parts)
    }

    private static func sentences(_ parts: [String]) -> String {
        parts.filter { !$0.isEmpty }.joined(separator: " ")
    }
}
