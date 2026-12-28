import Foundation

/// O que a janela da ação mostra, pela ordem em que uma ação o percorre: a
/// leitura do pool, o ecrã da própria ação (a confirmação, nas que a têm), os
/// passos e o resultado.
public enum ActionPhase {
    /// A leitura dos pools depois do gesto: «Reading Work…».
    case reading(Pool)
    /// O ecrã que o lugar da ação mostra: a confirmação, a lista das
    /// prioridades, a espera do início de sessão.
    case slot(AccountCommand, any ActionSlotModel)
    /// Os passos da alteração, do conferir ao verificar.
    case steps(ActionSteps)
    /// A recusa por o estado ter mudado desde o ecrã onde o utilizador aprovou a
    /// alteração: a confirmação, a lista das prioridades ou a janela da ação
    /// interrompida. Nada foi escrito.
    case changed(ChangedSinceConfirmed)
    /// A ação interrompida, ao arrancar: o estado de agora e o de antes, à
    /// espera do gesto. Nada é automático.
    case interrupted(InterruptedAction)
    /// A ação interrompida cujo pool alvo a app não conseguiu ler: a janela di-lo,
    /// com «Done», e a ação fica por rever no arranque seguinte.
    case interruptedNotRead(InterruptedActionNotRead)
    /// A ação parou sem nada ter sido aplicado, por algo que só a leitura mostrou.
    case stopped(ActionStop)
    /// O resultado.
    case result(ActionResult)

    /// A ação corre: a janela não fecha.
    public var isRunning: Bool {
        switch self {
        case .reading, .steps: true
        case .slot, .changed, .interrupted, .interruptedNotRead, .stopped, .result: false
        }
    }
}

/// Os passos de uma alteração, com o título que a janela tem enquanto correm.
public struct ActionSteps: Hashable, Sendable {
    public let title: String
    public var steps: [ActionStep]

    public init(title: String, steps: [ActionStep]) {
        self.title = title
        self.steps = steps
    }
}

/// Um passo da janela da ação: tem uma roda enquanto corre e o visto quando acaba.
public struct ActionStep: Hashable, Sendable {
    public enum Kind: Hashable, Sendable {
        /// A leitura do pool alvo imediatamente antes de escrever, contra o que
        /// o ecrã onde o utilizador aprovou a alteração mostrou.
        case targetUnchanged(Pool, since: ApprovedIn = .confirmation)
        /// A escrita, com o texto que a ação lhe dá: «Disabling…».
        case writing(String)
        /// A leitura dos pools depois de escrever.
        case verifying
        /// A reposição do estado anterior.
        case restoring
    }

    public let kind: Kind
    public var isDone: Bool

    public init(_ kind: Kind, isDone: Bool = false) {
        self.kind = kind
        self.isDone = isDone
    }
}

/// O ecrã onde o utilizador aprovou a alteração: o pool alvo confere-se, antes de
/// escrever, contra o que esse ecrã mostrou, e os textos dos passos e da recusa
/// falam dele.
public enum ApprovedIn: Hashable, Sendable {
    /// A confirmação: desativar e reativar.
    case confirmation
    /// A lista das prioridades: mudar prioridades não tem confirmação à parte.
    case prioritiesList
    /// A janela da ação interrompida: a reposição não tem confirmação, e o pool
    /// alvo confere-se contra o que essa janela mostrou.
    case interruptedAction
}

/// O que mudou no pool alvo entre o ecrã onde o utilizador aprovou a alteração
/// (`ApprovedIn`) e a leitura antes de escrever. Só conta o que mudou nas contas do provider da ação.
public struct ChangedSinceConfirmed: Hashable, Sendable {
    public let pool: Pool
    public let changes: [TargetChange]
    /// O ecrã onde o utilizador aprovou a alteração.
    public let since: ApprovedIn

    public init(pool: Pool, changes: [TargetChange], since: ApprovedIn = .confirmation) {
        self.pool = pool
        self.changes = changes
        self.since = since
    }
}

/// Uma diferença entre o que o ecrã onde o utilizador aprovou a alteração mostrou
/// e o que o pool alvo tem agora.
public enum TargetChange: Hashable, Sendable {
    /// A conta estava no pool e já não está. Vem como estava.
    case left(Account)
    /// A conta não estava no pool e agora está.
    case joined(Account)
    /// O estado da conta mudou. A conta vem como está agora.
    case state(Account, was: AccountState)
    /// A prioridade da conta mudou. A conta vem como está agora.
    case priority(Account, was: Int)
}

/// Porque é que uma ação parou sem nada ter sido aplicado.
public enum ActionStop: Hashable, Sendable {
    /// O pool alvo não respondeu à leitura.
    case targetUnreachable(Pool)
    /// O pool alvo ficou sem acesso.
    case targetNoAccess(Pool, NoAccessReason)
    /// A conta já não está no pool.
    case accountNotFound(Account)
    /// A leitura mostrou a ação indisponível, por uma razão que o menu da conta
    /// também sabe dizer.
    case unavailable(Unavailability, in: Pool)
    /// A intenção não ficou no registo de alterações: sem ela nada se escreve.
    case changeLogNotSaved(Pool)
}

/// O resultado de uma ação, tal como a janela o mostra.
public struct ActionResult: Hashable, Sendable {
    /// O símbolo antes do título.
    public enum Mark: Hashable, Sendable {
        /// O visto: feita e verificada.
        case done
        /// O triângulo: não se fez, ou foi reposta.
        case notDone
        /// O octógono: não foi possível repor o estado anterior.
        case notRestored
    }

    public let mark: Mark
    public let title: String
    /// O que foi verificado e o que ficou por verificar.
    public let body: String
    /// Se a janela oferece «Try Again», que recomeça do princípio.
    public let offersTryAgain: Bool

    public init(mark: Mark, title: String, body: String, offersTryAgain: Bool = false) {
        self.mark = mark
        self.title = title
        self.body = body
        self.offersTryAgain = offersTryAgain
    }
}
