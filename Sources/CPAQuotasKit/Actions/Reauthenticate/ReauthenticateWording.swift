/// Os textos de reautenticar, como o ADR 0012 os escreve: a janela antes de
/// começar, os passos da espera, o campo de colar o endereço e os desfechos.
///
/// É o único sítio destes textos, que estão na tabela «Vocabulário» do ADR 0003.
/// Os comuns às três ações (os botões, a conta, os outros pools) são de
/// `ActionWording`.
public enum ReauthenticateWording {
    /// «Continue», para entregar o endereço colado.
    public static let `continue` = "Continue"

    // MARK: - Antes de começar

    /// «Reauthenticate Codex · r…@example.org in Work»
    public static func title(_ account: Account) -> String {
        "Reauthenticate \(target(account))"
    }

    /// «Sign in as r…@example.org in the browser. Work accepts only this account.»
    public static func signInAs(_ account: Account) -> String {
        "Sign in as \(account.maskedAddress) in the browser. \(account.pool.name) accepts only this account."
    }

    // MARK: - A espera

    public static func step(_ kind: ReauthenticationStep.Kind) -> String {
        switch kind {
        case .confirmed(let pool): "\(pool.name) confirmed the account"
        case .browserOpened: "Browser opened"
        case .waiting(let secondsLeft): "Waiting for sign-in… \(countdown(secondsLeft)) left"
        case .verifying: ActionWording.step(.verifying)
        }
    }

    /// O que a janela diz quando a porta de retorno está ocupada.
    public static func portInUse(_ port: Int) -> String {
        "Port \(port) is in use, so the browser cannot return here. After signing in, copy the address from the browser's address bar and paste it below."
    }

    /// «4:52»: minutos e segundos.
    static func countdown(_ seconds: Int) -> String {
        let seconds = max(seconds, 0)
        let rest = seconds % 60
        return "\(seconds / 60):\(rest < 10 ? "0" : "")\(rest)"
    }

    // MARK: - Os desfechos

    /// Um início de sessão que o pool aceitou, pelo que a releitura dos
    /// pools mostrou. Só se diz que a conta pode voltar a servir quando a
    /// releitura a mostra ativa, uma só credencial, com `disabled` e `priority`
    /// como estavam. Leva o visto só então, e só sem outro pool, lido antes e
    /// depois, mudado (ADR 0018).
    /// - Parameters:
    ///   - lastState: o estado da conta na releitura do pool alvo; `nil` com o
    ///     pool por ler, ou sem uma só credencial da conta.
    ///   - otherPools: como ficaram os outros pools, como o resultado de
    ///     qualquer ação o diz.
    static func reauthenticated(
        _ account: Account, _ comparison: PoolsComparison, lastState: AccountState?, otherPools: String
    ) -> ActionResult {
        let pool = account.pool
        let canServe = comparison.target == .asRequested && lastState == .active
        let opening =
            switch comparison.target {
            case .notRead: "\(pool.name) was not read: not verified there."
            case .asBefore, .other: "\(pool.name) changed during the action."
            // Sem nada pedido, o alvo fica «como pedido» quando nada mudou nele.
            case .asRequested:
                canServe
                    ? "Verified: the account can serve again, with the same priority."
                    : lastRead(lastState ?? account.state, in: pool)
            }
        return ActionResult(
            mark: canServe && comparison.isConfirmed ? .done : .notDone, title: "Reauthenticated \(target(account))",
            body: sentences(opening, otherPools))
    }

    /// O pool aceitou o início de sessão e a releitura mostra a conta ainda sem
    /// poder servir, com o seu estado: «Last read: Token expired in Work.».
    static func lastRead(_ state: AccountState, in pool: Pool) -> String {
        "Last read: \(ActionWording.state(state)) in \(pool.name)."
    }

    /// A recusa de identidade. Nunca diz quem entrou: a app não o sabe.
    /// - Parameter target: como ficou o pool alvo na releitura depois da
    ///   recusa. Só com ele lido e sem mudanças se diz que nada mudou.
    static func wrongAccount(_ account: Account, target: PoolsComparison.Target) -> ActionResult {
        let pool = account.pool.name
        let closing =
            switch target {
            case .asRequested: "Nothing changed."
            case .notRead: "\(pool) was not read afterwards: not verified that nothing changed."
            case .asBefore, .other: "\(pool) changed during the action."
            }
        return ActionResult(
            mark: .notDone, title: "Wrong account",
            body: "Expected \(self.target(account)). Another account signed in. \(closing)", offersTryAgain: true)
    }

    static let timedOut = ActionResult(
        mark: .notDone, title: "Sign-in timed out", body: "No sign-in arrived in 5 minutes. The account is as it was.",
        offersTryAgain: true)

    /// O pool não confirmou a conta: o browser não abriu.
    static func notConfirmed(_ account: Account) -> ActionResult {
        let pool = account.pool.name
        let provider = account.provider
        return ActionResult(
            mark: .notDone, title: "Reauthenticate is unavailable in \(pool)",
            body:
                "\(pool) did not confirm the account for this sign-in. Requires CLIProxyAPI \(provider.minimumReauthenticationVersion) or later for \(provider.name). The browser was not opened. Nothing changed."
        )
    }

    /// No gesto, a conta já não era uma conta a reautenticar, seja qual for a
    /// razão: o token renovado, a conta desativada, ou noutro estado.
    static func nothingToReauthenticate(_ account: Account) -> ActionResult {
        ActionResult(
            mark: .notDone, title: "Nothing to reauthenticate",
            body: "\(target(account)) no longer needs it. Nothing changed.")
    }

    /// Qualquer outra falha.
    static func failed(_ account: Account) -> ActionResult {
        ActionResult(
            mark: .notDone, title: "Could not reauthenticate \(target(account))",
            body: "\(account.pool.name) reported an error during sign-in. The account is as it was.",
            offersTryAgain: true)
    }

    /// «Codex · r…@example.org in Work»
    private static func target(_ account: Account) -> String {
        "\(ActionWording.account(account)) in \(account.pool.name)"
    }

    private static func sentences(_ parts: String...) -> String {
        parts.filter { !$0.isEmpty }.joined(separator: " ")
    }
}
