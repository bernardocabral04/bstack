import Foundation

/// O lugar de uma ação com efeito: o que é só dela. O condutor traz o caminho
/// comum (ler antes, conferir, registar, escrever, verificar, repor) e a janela;
/// cada ação preenche o seu lugar com o que mostra e o que pede.
@MainActor
public protocol ActionSlot {
    /// Os comandos do menu da conta que este lugar conduz. Vazio enquanto o
    /// lugar não tem comportamento: o comando não se oferece na app.
    var commands: Set<AccountCommand> { get }

    /// Conduz a ação, depois de a leitura do gesto a mostrar possível. Mostra
    /// os seus ecrãs por `run.show`, aplica a alteração por `run.apply` e
    /// devolve como a ação acaba.
    func run(_ command: AccountCommand, in run: ActionRun) async -> ActionEnd
}

/// O que o ecrã de um lugar guarda: a confirmação, a ordem escolhida, a espera.
/// É do lugar; o condutor só precisa de lhe dizer que a janela se fechou.
@MainActor
public protocol ActionSlotModel: AnyObject {
    /// O utilizador fechou a janela: o lugar acaba a ação sem alterar nada.
    func cancel()
}

/// Como uma ação acaba.
public enum ActionEnd: Sendable {
    /// O utilizador desistiu: a janela fecha e nada mudou.
    case closed
    /// A ação parou antes de escrever.
    case stopped(ActionStop)
    /// A ação tem um resultado para mostrar.
    case result(ActionResult)
}

/// Os lugares das três ações com efeito.
@MainActor
public struct ActionSlots {
    private let slots: [any ActionSlot]

    public init(
        disable: DisableSlot = DisableSlot(),
        priorities: PrioritiesSlot = PrioritiesSlot(),
        reauthenticate: ReauthenticateSlot = ReauthenticateSlot()
    ) {
        self.init([disable, priorities, reauthenticate])
    }

    init(_ slots: [any ActionSlot]) {
        self.slots = slots
    }

    /// O lugar que conduz o comando; `nil` enquanto nenhum o conduz.
    func slot(for command: AccountCommand) -> (any ActionSlot)? {
        slots.first { $0.commands.contains(command) }
    }

    /// Os comandos que algum lugar conduz: os que a app oferece.
    public var commands: Set<AccountCommand> {
        slots.reduce(into: []) { $0.formUnion($1.commands) }
    }
}

/// A alteração que uma ação pede ao pool alvo, para o caminho comum a aplicar.
public struct ChangePlan: Sendable {
    /// O tipo de ação, como o registo de alterações o guarda.
    public let action: ChangeLogAction
    /// O título da janela enquanto os passos correm.
    public let title: String
    /// O texto do passo da escrita: «Disabling…».
    public let writingStep: String
    /// O que se pede a cada conta, pela ordem em que se escreve.
    public let changes: [RequestedChange]
    /// A ação interrompida que esta alteração repõe. A intenção dela já está no
    /// registo e serve esta: não se regista outra, e o desfecho fecha-a.
    public let resuming: ChangeLogEntry.ID?
    /// O ecrã onde o utilizador aprovou a alteração: o passo de conferir e a
    /// recusa falam dele.
    public let approvedIn: ApprovedIn

    public init(
        action: ChangeLogAction, title: String, writingStep: String, changes: [RequestedChange],
        resuming: ChangeLogEntry.ID? = nil, approvedIn: ApprovedIn = .confirmation
    ) {
        self.action = action
        self.title = title
        self.writingStep = writingStep
        self.changes = changes
        self.resuming = resuming
        self.approvedIn = approvedIn
    }
}

/// O que deu pedir uma alteração ao caminho comum.
public enum ChangeAttempt: Sendable {
    /// As contas do provider da ação no pool alvo mudaram desde a confirmação,
    /// desde a lista ou desde a janela da ação interrompida, e o utilizador quer
    /// rever: nada foi escrito, e `run` traz o estado novo para esse ecrã.
    case review
    /// As contas do provider da ação no pool alvo mudaram e o utilizador desistiu.
    case closed
    /// A ação parou antes de escrever.
    case stopped(ActionStop)
    /// A alteração foi pedida ao pool: acabou assim.
    case finished(ChangeOutcome)
}

/// Como acabou uma alteração pedida ao pool.
public struct ChangeOutcome: Hashable, Sendable {
    public enum Kind: Hashable, Sendable {
        /// Feita e verificada: o alvo mudou como pedido e nenhum outro pool,
        /// lido antes e depois, mudou.
        case done
        /// Não se fez: o pool alvo ficou como estava, sem nada a repor.
        case notApplied
        /// Falhou ou não se confirmou, e o estado anterior foi reposto e verificado.
        case restored
        /// Não foi possível repor o estado anterior.
        case notRestored
        /// Não se fez: outra mão mudou, durante a ação, um campo em que a ação
        /// escreveu, para um valor que não é o de antes nem o pedido. A app
        /// deixou-o como está (`leftAsIs`); o que as outras contas da ação
        /// tinham com o valor pedido foi reposto e verificado (ADR 0021).
        case leftAsIs
        /// Não se fez: uma escrita ficou sem resposta, e a verificação mostra a
        /// sua conta como estava. Pode ainda chegar ao serviço e ser aplicada
        /// depois da leitura (ADR 0021). O que as outras contas da ação tinham
        /// com o valor pedido foi reposto e verificado.
        case mayStillBeApplied
        /// O pool alvo não respondeu à leitura depois de uma escrita que pode ter
        /// sido aplicada: não se sabe o que ficou, e nada se repôs (ADR 0021).
        /// Ou a reposição foi escrita e o pool alvo não respondeu à leitura
        /// depois dela (`wasWrittenBack`, ask 29).
        case notVerified
    }

    public let kind: Kind
    /// Os outros pools que não mudaram, pela última leitura que os comparou.
    public let unchangedPools: [Pool]
    /// Os outros pools que mudaram durante a ação.
    public let changedPools: [Pool]
    /// Os outros pools que ficaram fora da comparação: não foram lidos antes,
    /// ou ficaram por ler depois.
    public let unverifiedPools: [Pool]
    /// O pool alvo como ficou na última leitura que o leu.
    public let lastReading: PoolListing
    /// As contas que outra mão mudou durante a ação e que a app deixou como
    /// estão, como a última leitura as deu. Só numa ação `leftAsIs`.
    public var leftAsIs: [Account] = []
    /// Uma escrita da ação ficou sem resposta: não se sabe se chegou ao serviço.
    public var hadUnansweredWrite = false
    /// Uma escrita da ação foi recusada, ou aceite só em parte: sabe-se que não
    /// foi aplicada toda (ask 37).
    public var hadRefusedWrite = false
    /// O pool alvo não respondeu à leitura de verificação depois da escrita.
    public var targetNotReadAfter = false
    /// As outras contas do provider da ação no pool alvo que mudaram durante a
    /// ação, como a última leitura as deu. O resultado di-las no lugar de
    /// «Nothing changed.» (ask 29).
    public var otherAccountsChanged: [Account] = []
    /// Numa ação `notVerified`: a reposição foi escrita, e o pool alvo não
    /// respondeu à leitura depois dela (ask 29).
    public var wasWrittenBack = false
    /// A ação que pediu a alteração: alguns textos do resultado são só de uma
    /// ação (ask 37).
    public var action: ChangeLogAction?
}
