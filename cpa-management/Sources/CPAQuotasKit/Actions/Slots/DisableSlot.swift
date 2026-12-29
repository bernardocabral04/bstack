/// O lugar de desativar e reativar uma conta num pool: mostra a confirmação com
/// o alvo e o impacto, pede ao caminho comum que escreva `disabled` e diz o que
/// ficou verificado.
///
/// A janela nunca pede a ação contrária ao gesto: quando a leitura do gesto, ou
/// a de depois de «Review», mostra a conta já como o gesto pedia, a ação para
/// com «Nothing to disable» ou «Nothing to enable», sem escrever nem registar.
/// Uma conta desativada só se reativa, mesmo que entretanto tenha ficado com o
/// token expirado. Cada confirmação vale só para a alteração que mostra: quando
/// o pool mudou entre a confirmação e a escrita, a seguinte é nova.
public struct DisableSlot: ActionSlot {
    public init() {}

    public var commands: Set<AccountCommand> { [.disable, .enable] }

    public func run(_ command: AccountCommand, in run: ActionRun) async -> ActionEnd {
        while true {
            // A conta já está como o gesto pedia: não há nada a confirmar.
            guard run.isStillOffered else {
                return .result(DisableWording.nothingToChange(command, on: run.account))
            }
            let target = run.account
            let listings = Pool.allCases.compactMap { pool in pool == run.pool ? run.listing : run.before[pool]?.listing }
            let content = DisableConfirmation(
                command, for: target, among: listings, unreadPools: run.unreadPools, at: run.clock.now)
            let model = DisableConfirmationModel(content)
            run.show(model)
            guard await model.gesture() else { return .closed }

            let disables = content.command == .disable
            let plan = ChangePlan(
                action: disables ? .disable : .enable, title: content.title,
                writingStep: DisableWording.writingStep(content.command),
                changes: [RequestedChange(target.credentialName, disabled: disables)])
            switch await run.apply(plan) {
            case .review: continue
            case .closed: return .closed
            case .stopped(let stop): return .stopped(stop)
            case .finished(let outcome):
                return .result(DisableWording.result(of: content.command, on: target, outcome))
            }
        }
    }
}
