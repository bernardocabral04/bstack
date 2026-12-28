import Foundation

/// A ação interrompida (`interruptedAction`): uma ação com efeito cuja intenção
/// ficou no registo de alterações sem desfecho, por a app ter fechado a meio.
///
/// Junta a intenção ao pool alvo como a app o leu ao arrancar: o que está agora,
/// o que estava antes da ação e o que há a escrever para o repor. Não escreve
/// nada: repor só acontece pelo gesto, e pelo caminho comum.
public struct InterruptedAction: Hashable, Sendable {
    /// A intenção sem desfecho.
    public let entry: ChangeLogEntry
    /// O pool alvo, como a app o leu agora.
    public let now: PoolListing
    /// A hora dessa leitura.
    public let readAt: Date

    public init(_ entry: ChangeLogEntry, now: PoolListing, readAt: Date) {
        self.entry = entry
        self.now = now
        self.readAt = readAt
    }

    /// O pool alvo como estava antes da ação: o de agora, com as contas em que a
    /// ação escrevia de volta aos valores que o registo guarda.
    public var before: PoolListing {
        let accounts = now.accounts.map { account in
            guard let recorded = recorded(account) else { return account }
            return account.with(recorded.before)
        }
        return PoolListing(
            pool: now.pool, version: now.version, accounts: accounts,
            unreadableAccountCount: now.unreadableAccountCount)
    }

    /// Há alguma coisa a repor: o pool tem, numa conta que ainda é uma só
    /// credencial dele, um campo diferente do que o registo guarda de antes.
    public var canRestore: Bool { restore != nil }

    /// A reposição desativa uma conta: repor uma reativação. O botão que repõe
    /// tem então o texto na cor da ação destrutiva, como «Disable».
    public var restoreIsDestructive: Bool { restore?.command == .disable }

    /// O aviso destacado da reposição que desativa uma conta, quando depois dela
    /// nenhuma conta desse provider pode servir no pool. Sai da regra da
    /// confirmação de desativar, sobre o pool como a janela o mostra. Não impede
    /// repor.
    public var warning: String? {
        guard let restore, restore.command == .disable else { return nil }
        return DisableConfirmation(.disable, for: restore.account, among: [now], unreadPools: [], at: readAt).warning
    }

    /// A conta registada com este hash, quando a conta é uma só credencial do
    /// pool: um `name` repetido não tem alvo.
    func recorded(_ account: Account) -> ChangeLogAccount? {
        guard now.accounts.count(where: { $0.identityHash == account.identityHash }) == 1 else { return nil }
        return entry.accounts.first { $0.identityHash == account.identityHash }
    }

    /// A conta do pool que a ação registou, quando é uma só credencial dele.
    func current(_ recorded: ChangeLogAccount) -> Account? {
        let matching = now.accounts.filter { $0.identityHash == recorded.identityHash }
        return matching.count == 1 ? matching[0] : nil
    }

    /// A reposição: a ação que volta a pôr o estado anterior, pelo caminho comum.
    /// `nil` quando não há nada a repor.
    var restore: InterruptedRestore? {
        var rising: [RequestedChange] = []
        var falling: [RequestedChange] = []
        var target: Account?
        for recorded in entry.accounts {
            guard let account = current(recorded) else { continue }
            var disabled = recorded.before.disabled
            var priority = recorded.before.priority
            if disabled == (account.state == .disabled) { disabled = nil }
            if priority == account.priority { priority = nil }
            guard disabled != nil || priority != nil else { continue }
            let change = RequestedChange(account.credentialName, disabled: disabled, priority: priority)
            // Como numa mudança de prioridades: primeiro as que sobem, depois as
            // que descem, para a meio as contas ficarem a alternar.
            if let priority, priority < account.priority { falling.append(change) } else { rising.append(change) }
            target = target ?? account
        }
        guard let target else { return nil }
        let changes = rising + falling
        switch entry.action {
        case .disable, .enable:
            // Repor uma desativação é reativar, e o contrário.
            let disables = changes.first?.disabled == true
            return InterruptedRestore(command: disables ? .disable : .enable, account: target, changes: changes)
        case .changePriorities:
            return InterruptedRestore(command: .changePriorities, account: target, changes: changes)
        case .reauthenticate:
            // Uma reautenticação nunca é uma ação interrompida.
            return nil
        }
    }
}

/// Uma ação interrompida cujo pool alvo a app não conseguiu ler ao arrancar: não
/// respondeu, ficou sem acesso, ou só se leu em parte. A janela di-lo, sem os
/// quadros nem os gestos, e a ação fica por rever no arranque seguinte.
public struct InterruptedActionNotRead: Hashable, Sendable {
    /// A intenção sem desfecho.
    public let entry: ChangeLogEntry
    /// Porque é que o pool alvo não se leu, como o caminho comum o diria.
    public let stop: ActionStop
    /// A hora da tentativa de leitura.
    public let readAt: Date

    public init(_ entry: ChangeLogEntry, stop: ActionStop, readAt: Date) {
        self.entry = entry
        self.stop = stop
        self.readAt = readAt
    }
}

/// A reposição de uma ação interrompida: uma ação como as outras, com os seus
/// passos e o seu resultado. Repor uma desativação é reativar a conta; repor uma
/// mudança de prioridades é mudar as prioridades para a ordem de antes.
struct InterruptedRestore: Sendable {
    /// O comando que a reposição é.
    let command: AccountCommand
    /// A conta alvo, como o pool a deu agora: numa mudança de prioridades, a
    /// primeira que há a repor.
    let account: Account
    /// O que se escreve, pela ordem da escrita.
    let changes: [RequestedChange]

    /// A alteração a pedir ao caminho comum. A intenção que ficou no registo
    /// serve a reposição, e o desfecho fecha-a. A reposição não tem
    /// confirmação: o pool alvo confere-se contra o que a janela mostrou.
    func plan(resuming entry: ChangeLogEntry) -> ChangePlan {
        switch command {
        case .changePriorities:
            ChangePlan(
                action: entry.action, title: PrioritiesWording.title(of: account.provider, in: account.pool),
                writingStep: PrioritiesWording.writingStep, changes: changes, resuming: entry.id,
                approvedIn: .interruptedAction)
        default:
            ChangePlan(
                action: entry.action, title: DisableWording.confirmationTitle(command, on: account),
                writingStep: DisableWording.writingStep(command), changes: changes, resuming: entry.id,
                approvedIn: .interruptedAction)
        }
    }

    /// O resultado, como o da ação que a reposição é. Quando a reposição falha e
    /// o caminho comum devolve as contas ao estado em que a ação as deixou, o
    /// estado anterior não ficou reposto: o resultado di-lo.
    func result(of outcome: ChangeOutcome) -> ActionResult {
        if outcome.kind == .restored {
            return InterruptedWording.notRestored(command, on: account, outcome)
        }
        return switch command {
        case .changePriorities: PrioritiesWording.result(of: outcome, for: account.provider, in: account.pool)
        default: DisableWording.result(of: command, on: account, outcome)
        }
    }
}

extension Account {
    /// A conta com os campos registados no lugar dos de agora. Uma conta que
    /// não estava desativada tinha o estado de agora, ou estava ativa se agora
    /// está desativada: o registo só guarda `disabled`.
    func with(_ fields: ChangeLogFields) -> Account {
        var state = self.state
        if let disabled = fields.disabled {
            if disabled { state = .disabled } else if state == .disabled { state = .active }
        }
        return Account(
            pool: pool, provider: provider, id: id, credentialName: credentialName, identityHash: identityHash,
            maskedAddress: maskedAddress, state: state, priority: fields.priority ?? priority,
            modelPauses: modelPauses, windows: windows)
    }
}
