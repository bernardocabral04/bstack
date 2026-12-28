/// Os textos comuns da janela da ação: os que valem para as três ações com
/// efeito. Escrevem-se como os ADR 0012, 0018 e 0021 os escrevem; os que são só de uma
/// ação (a confirmação, o título do resultado) são do lugar dessa ação.
///
/// É o único sítio destes textos, que estão na tabela «Vocabulário» do ADR 0003.
public enum ActionWording {
    // MARK: - Os botões

    public static let cancel = "Cancel"
    public static let done = "Done"
    public static let review = "Review"
    public static let tryAgain = "Try Again"

    // MARK: - A conta, a leitura e os passos

    /// A conta pelo provider e pelo endereço mascarado: «Claude · w…@example.com».
    public static func account(_ account: Account) -> String {
        self.account(account.provider, account.maskedAddress)
    }

    /// A conta pelo provider e pelo endereço mascarado, como o registo de
    /// alterações a guarda: «Claude · w…@example.com».
    public static func account(_ provider: Provider, _ maskedAddress: String) -> String {
        "\(provider.name) · \(maskedAddress)"
    }

    /// O estado de uma conta, como a linha da conta o escreve. A linha de uma
    /// conta ativa não diz o estado: «Active» só se escreve na janela da ação.
    public static func state(_ state: AccountState) -> String {
        switch state {
        case .active: "Active"
        case .tokenExpired: "Token expired"
        case .needsReauthentication: "Needs reauthentication"
        case .unavailable: "Unavailable"
        case .error: "Error"
        case .disabled: "Disabled"
        case .unknown: "Unknown state"
        }
    }

    /// A leitura dos pools depois do gesto: «Reading Work…».
    public static func reading(_ pool: Pool) -> String {
        "Reading \(pool.name)…"
    }

    public static func step(_ kind: ActionStep.Kind) -> String {
        switch kind {
        case .targetUnchanged(let pool, let since): "\(pool.name) unchanged since \(approval(since))"
        case .writing(let text): text
        case .verifying: "Verifying the pools…"
        case .restoring: "Restoring the previous state…"
        }
    }

    // MARK: - A recusa por o estado ter mudado

    public static func changedTitle(of changed: ChangedSinceConfirmed) -> String {
        "\(changed.pool.name) changed since \(approval(changed.since))"
    }

    /// O que mudou, uma linha por diferença.
    public static func changes(_ changed: ChangedSinceConfirmed) -> [String] {
        changed.changes.map { change in
            switch change {
            case .left(let account): "\(self.account(account)) is no longer in \(changed.pool.name)."
            case .joined(let account): "\(self.account(account)) was added to \(changed.pool.name)."
            case .state(let account, _): "\(self.account(account)) · \(state(account.state))"
            case .priority(let account, _): "\(self.account(account)) changed priority."
            }
        }
    }

    public static func changedClosing(of changed: ChangedSinceConfirmed) -> String {
        switch changed.since {
        case .confirmation: "Nothing was written. Review the new state and confirm again."
        case .prioritiesList, .interruptedAction: "Nothing was written. Review the new state and choose again."
        }
    }

    /// O que o utilizador fez antes da escrita: «you confirmed», «you chose the
    /// order» em mudar prioridades, ou «the window showed it» na reposição de uma
    /// ação interrompida. Estas duas não têm confirmação.
    private static func approval(_ since: ApprovedIn) -> String {
        switch since {
        case .confirmation: "you confirmed"
        case .prioritiesList: "you chose the order"
        case .interruptedAction: "the window showed it"
        }
    }

    // MARK: - A confirmação

    /// O aviso de que outros pools ficaram por ler, para a confirmação. `nil`
    /// quando foram todos lidos.
    public static func unreadPools(_ pools: [Pool]) -> String? {
        guard !pools.isEmpty else { return nil }
        let verb = pools.count == 1 ? "was" : "were"
        return "\(list(pools)) \(verb) not read. The list of other pools with this account may be incomplete."
    }

    // MARK: - O resultado

    /// O símbolo antes do título do resultado de uma alteração.
    public static func mark(of kind: ChangeOutcome.Kind) -> ActionResult.Mark {
        switch kind {
        case .done: .done
        // A app não sabe o que ficou, ou deixou uma conta como outra mão a pôs:
        // a ação não se fez, e nenhuma reposição falhou (ADR 0021).
        case .notApplied, .restored, .leftAsIs, .mayStillBeApplied, .notVerified: .notDone
        case .notRestored: .notRestored
        }
    }

    /// Como ficaram os outros pools: os que não mudaram, os que mudaram e os que
    /// ficaram por verificar.
    public static func otherPools(_ outcome: ChangeOutcome) -> String {
        var sentences: [String] = []
        if !outcome.unchangedPools.isEmpty {
            sentences.append("\(list(outcome.unchangedPools)) did not change.")
        }
        if !outcome.changedPools.isEmpty {
            sentences.append(changedDuringTheAction(outcome.changedPools))
        }
        if !outcome.unverifiedPools.isEmpty {
            let verb = outcome.unverifiedPools.count == 1 ? "was" : "were"
            sentences.append("\(list(outcome.unverifiedPools)) \(verb) not read: not verified there.")
        }
        return sentences.joined(separator: " ")
    }

    /// O que dizer de uma alteração que não se confirmou. Numa reposição que
    /// falhou é só a abertura: a ação junta em que estado ficou cada conta na
    /// última leitura.
    public static func notConfirmed(_ outcome: ChangeOutcome, in pool: Pool) -> String {
        switch outcome.kind {
        case .done:
            return ""
        case .restored where !outcome.changedPools.isEmpty:
            return "\(changedDuringTheAction(outcome.changedPools)) The previous state of \(pool.name) was restored and verified."
        case .restored:
            return "\(pool.name) did not confirm the change. The previous state was restored and verified. \(nothingChanged(outcome))"
        case .notApplied where Self.refusedWithTheTargetNotReadAfter(outcome):
            return "\(pool.name) refused the change and did not answer afterwards. Nothing changed."
        case .notApplied where !outcome.changedPools.isEmpty:
            // O alvo ficou como estava, mas não se pode dizer que nada mudou.
            return "\(pool.name) did not confirm the change. \(changedDuringTheAction(outcome.changedPools))"
        case .notApplied:
            return "\(pool.name) did not confirm the change. \(nothingChanged(outcome))"
        case .notRestored:
            return "\(pool.name) did not confirm the change, and restoring the previous state failed."
        case .leftAsIs:
            // A ação junta cada conta deixada como está, com a última leitura.
            return "\(pool.name) did not confirm the change."
        case .mayStillBeApplied:
            // A ação junta a última leitura e `mayStillBeApplied`.
            return "\(pool.name) did not answer the change."
        case .notVerified where outcome.wasWrittenBack:
            return "\(pool.name) did not confirm the change. The previous state was written back, and \(pool.name) did not answer afterwards: not verified."
        case .notVerified where outcome.hadUnansweredWrite:
            return "\(pool.name) did not answer the change or the read after it: not verified. Nothing was restored."
        case .notVerified where outcome.hadRefusedWrite:
            // Uma escrita aceite e a seguinte recusada (ask 37).
            return "\(pool.name) accepted only part of the change and did not answer afterwards: not verified. Nothing was restored."
        case .notVerified:
            return "\(pool.name) accepted the change and did not answer afterwards: not verified. Nothing was restored."
        }
    }

    /// Desativar ou reativar com a escrita recusada e o pool alvo por ler
    /// depois (ask 37): sabe-se que nada da ação ficou, sem o ler. Só nestas
    /// duas ações e com os outros pools como estavam, como o ADR 0003 o
    /// escreve; nos outros casos fica «did not confirm the change».
    private static func refusedWithTheTargetNotReadAfter(_ outcome: ChangeOutcome) -> Bool {
        guard outcome.action == .disable || outcome.action == .enable else { return false }
        return outcome.hadRefusedWrite && outcome.targetNotReadAfter && outcome.changedPools.isEmpty
            && outcome.otherAccountsChanged.isEmpty
    }

    /// Uma conta que outra mão mudou durante a ação e que a app deixou como
    /// está: «Claude · w…@example.com changed during the action and was left as
    /// it is. Last read: priority 8.».
    /// - Parameter lastRead: o que a última leitura diz do campo, como a ação o escreve.
    public static func leftAsIs(_ account: Account, lastRead: String) -> String {
        "\(self.account(account)) changed during the action and was left as it is. \(lastRead)"
    }

    /// Os outros pools que mudaram durante a ação, para os desfechos do ADR 0021:
    /// «Personal changed during the action.». Vazio quando nenhum mudou.
    public static func changedPools(_ outcome: ChangeOutcome) -> String {
        outcome.changedPools.isEmpty ? "" : changedDuringTheAction(outcome.changedPools)
    }

    /// Os outros pools que ficaram por verificar: «Studio was not read: not
    /// verified there.». Vazio quando foram todos verificados.
    public static func unverifiedPools(_ outcome: ChangeOutcome) -> String {
        otherPools(
            ChangeOutcome(
                kind: outcome.kind, unchangedPools: [], changedPools: [], unverifiedPools: outcome.unverifiedPools,
                lastReading: outcome.lastReading))
    }

    /// O fim do resultado de uma escrita sem resposta, depois da última leitura.
    public static let mayStillBeApplied = "The change may still be applied."

    // MARK: - A ação que parou sem alterar nada

    /// O que a janela diz de uma ação que parou sem nada ter sido aplicado.
    /// - Parameter noAccess: o que a faixa de um pool sem acesso diz, e o que
    ///   resolve o problema: são os textos do painel, e quem os tem é quem o desenha.
    public static func stopped(
        _ stop: ActionStop, noAccess: (Pool, NoAccessReason) -> (title: String, remedy: String)
    ) -> ActionResult {
        let nothingWritten = "Nothing was written."
        switch stop {
        case .targetUnreachable(let pool):
            return unreachable(pool)
        case .targetNoAccess(let pool, let reason):
            let band = noAccess(pool, reason)
            return ActionResult(mark: .notDone, title: band.title, body: "\(band.remedy) \(nothingWritten)")
        case .accountNotFound(let account):
            return ActionResult(
                mark: .notDone, title: "Account not found",
                body: "\(self.account(account)) is no longer in \(account.pool.name). Nothing changed.")
        case .unavailable(let reason, let pool):
            // A razão que o menu da conta diria, e que nada foi escrito. Uma
            // razão sem texto de menu é a de um pool que não foi lido.
            guard let title = reason.text(in: pool) else { return unreachable(pool) }
            return ActionResult(mark: .notDone, title: title, body: nothingWritten)
        case .changeLogNotSaved:
            return ActionResult(mark: .notDone, title: "Could not save the change log", body: nothingWritten)
        }
    }

    private static func unreachable(_ pool: Pool) -> ActionResult {
        ActionResult(
            mark: .notDone, title: "\(pool.name) unreachable",
            body: "\(pool.name) did not answer. Nothing was written.")
    }

    /// «Nothing changed.», ou, com outra conta do provider mudada no pool alvo
    /// durante a ação, essa conta: «Claude · d…@example.org changed during the
    /// action.» (ask 29). Uma frase por conta.
    private static func nothingChanged(_ outcome: ChangeOutcome) -> String {
        guard !outcome.otherAccountsChanged.isEmpty else { return "Nothing changed." }
        return outcome.otherAccountsChanged.map { "\(account($0)) changed during the action." }
            .joined(separator: " ")
    }

    private static func changedDuringTheAction(_ pools: [Pool]) -> String {
        "\(list(pools)) changed during the action."
    }

    /// «Personal», «Personal and Studio», ou «Personal, Work and Studio».
    static func list(_ pools: [Pool]) -> String {
        let names = pools.map(\.name)
        guard let last = names.last, names.count > 2 else { return names.joined(separator: " and ") }
        return "\(names.dropLast().joined(separator: ", ")) and \(last)"
    }
}
