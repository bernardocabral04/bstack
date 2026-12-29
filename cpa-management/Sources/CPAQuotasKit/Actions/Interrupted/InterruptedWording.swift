import Foundation

/// Os textos da ação interrompida, como o ADR 0012 os escreve. A reposição usa
/// os passos e o resultado da ação que é: os de `DisableWording` e de
/// `PrioritiesWording`.
///
/// É o único sítio destes textos, que estão na tabela «Vocabulário» do ADR 0003.
public enum InterruptedWording {
    public static let title = "An action was interrupted"

    /// Os títulos dos dois quadros.
    public static let now = "Now"
    public static let before = "Before the action"

    /// Os botões: «Keep As Is» é o predefinido.
    public static let keepAsIs = "Keep As Is"
    public static let restore = "Restore Previous State"

    /// O que ficou a meio e quando: «CPA Quotas closed at 17:58 while changing
    /// Claude priorities in Personal. Nothing else was written since.», ou «…
    /// while disabling Claude · w…@example.com in Work. …» e «… while enabling
    /// Claude · k…@example.org in Studio. …». A hora é a da intenção, com o
    /// dia quando não é o da leitura.
    /// - Returns: `nil` numa reautenticação, que nunca é uma ação interrompida.
    public static func sentence(of interrupted: InterruptedAction, in region: RegionSettings) -> String? {
        sentence(of: interrupted.entry, readAt: interrupted.readAt, in: region)
    }

    /// A mesma frase, para uma intenção e a hora a que a app tentou ler o pool:
    /// é também a da janela com o pool alvo por ler.
    public static func sentence(of entry: ChangeLogEntry, readAt: Date, in region: RegionSettings) -> String? {
        let time = CompactNumber.dayAndClock(entry.time, at: readAt, in: region)
        let doing: String
        switch entry.action {
        case .changePriorities:
            doing = "changing \(entry.provider.name) priorities in \(entry.pool.name)"
        case .disable, .enable:
            // Desativar e reativar escrevem numa só conta.
            guard let account = entry.accounts.first else { return nil }
            let verb = entry.action == .disable ? "disabling" : "enabling"
            doing = "\(verb) \(ActionWording.account(entry.provider, account.maskedAddress)) in \(entry.pool.name)"
        case .reauthenticate:
            return nil
        }
        return "CPA Quotas closed at \(time) while \(doing). Nothing else was written since."
    }

    /// O corpo da janela com o pool alvo por ler, depois da frase da ação: o que
    /// o caminho comum dá a essa razão, como «Work did not answer. Nothing was
    /// written.». Com o pool lido só em parte, a razão vai à frente, porque o
    /// título da janela é o da ação interrompida: «Work incomplete. Nothing was
    /// written.» (ask 27).
    /// - Parameter noAccess: o que a faixa de um pool sem acesso diz, e o que
    ///   resolve o problema, com as palavras do painel.
    public static func body(
        of notRead: InterruptedActionNotRead, noAccess: (Pool, NoAccessReason) -> (title: String, remedy: String)
    ) -> String {
        let stopped = ActionWording.stopped(notRead.stop, noAccess: noAccess)
        guard case .unavailable(.pool(.incomplete), _) = notRead.stop else { return stopped.body }
        return "\(stopped.title). \(stopped.body)"
    }

    /// O resultado da reposição que falhou e que o caminho comum devolveu ao
    /// estado em que a ação interrompida o deixou: «Could not restore Claude ·
    /// w…@example.com in Work» · «Work did not confirm the change. The account
    /// is as CPA Quotas left it. Nothing changed.». Numa mudança de
    /// prioridades, a ordem. Com outro pool mudado durante a reposição, di-lo no
    /// lugar de «… did not confirm the change.» e não diz que nada mudou.
    static func notRestored(_ command: AccountCommand, on account: Account, _ outcome: ChangeOutcome) -> ActionResult {
        let pool = account.pool
        let title: String
        let left: String
        switch command {
        case .changePriorities:
            title = "Could not restore \(account.provider.name) priorities in \(pool.name)"
            left = "The order is as CPA Quotas left it."
        default:
            title = "Could not restore \(ActionWording.account(account)) in \(pool.name)"
            left = "The account is as CPA Quotas left it."
        }
        var sentences: [String]
        if outcome.changedPools.isEmpty {
            sentences = ["\(pool.name) did not confirm the change.", left, "Nothing changed."]
        } else {
            sentences = [ActionWording.otherPools(onlyChanged(outcome)), left]
        }
        let unverified = ActionWording.otherPools(onlyUnverified(outcome))
        if !unverified.isEmpty { sentences.append(unverified) }
        return ActionResult(mark: ActionWording.mark(of: outcome.kind), title: title, body: sentences.joined(separator: " "))
    }

    private static func onlyChanged(_ outcome: ChangeOutcome) -> ChangeOutcome {
        ChangeOutcome(
            kind: outcome.kind, unchangedPools: [], changedPools: outcome.changedPools, unverifiedPools: [],
            lastReading: outcome.lastReading)
    }

    private static func onlyUnverified(_ outcome: ChangeOutcome) -> ChangeOutcome {
        ChangeOutcome(
            kind: outcome.kind, unchangedPools: [], changedPools: [], unverifiedPools: outcome.unverifiedPools,
            lastReading: outcome.lastReading)
    }

    /// O que cada quadro diz: o pool alvo agora, e como estava antes da ação.
    /// Numa mudança de prioridades, a ordem das contas do provider; ao desativar
    /// ou reativar, a conta com o seu estado.
    public static func frames(of interrupted: InterruptedAction) -> (now: [String], before: [String]) {
        let entry = interrupted.entry
        switch entry.action {
        case .changePriorities:
            return (
                [PrioritiesWording.order(of: entry.provider, in: interrupted.now)],
                [PrioritiesWording.order(of: entry.provider, in: interrupted.before)]
            )
        case .reauthenticate:
            // Uma reautenticação nunca é uma ação interrompida.
            return ([], [])
        case .disable, .enable:
            var now: [String] = []
            var before: [String] = []
            for recorded in entry.accounts {
                let name = ActionWording.account(entry.provider, recorded.maskedAddress)
                let matching = interrupted.now.accounts.filter { $0.identityHash == recorded.identityHash }
                if matching.count == 1 {
                    now.append("\(name) · \(ActionWording.state(matching[0].state))")
                    before.append("\(name) · \(ActionWording.state(matching[0].with(recorded.before).state))")
                    continue
                }
                // Sem uma só credencial no pool, a conta já não tem alvo.
                now.append(
                    matching.isEmpty
                        ? "\(name) is no longer in \(entry.pool.name)."
                        : "\(AccountUnavailability.duplicateAccount.text(in: entry.pool) ?? "")."
                )
                before.append("\(name) · \(ActionWording.state(recorded.before.disabled == true ? .disabled : .active))")
            }
            return (now, before)
        }
    }
}
