/// O lugar de mudar prioridades. Mostra a lista das prioridades do provider no
/// pool alvo e, quando o utilizador carrega em «Change Priorities», aplica a ordem
/// escolhida pelo caminho comum, sem confirmação à parte. Os números e a ordem
/// das escritas são os da regra de `PoolListing.priorityWrites`: um pedido por
/// conta, só das contas cujo número muda, primeiro as que sobem. Se um pedido
/// falhar a meio, o caminho comum repõe as contas já alteradas.
///
/// Depois de uma mudança que correu bem não oferece nada: não há «repor a
/// ordem anterior», volta-se atrás mudando de novo.
public struct PrioritiesSlot: ActionSlot {
    public init() {}

    public var commands: Set<AccountCommand> { [.changePriorities] }

    public func run(_ command: AccountCommand, in run: ActionRun) async -> ActionEnd {
        let provider = run.account.provider
        while true {
            // O que a app só descobre no gesto, ou depois de «Review», diz-se na
            // janela: o provider ficou com uma só conta, e não há ordem a escolher.
            guard run.isStillOffered else {
                return .result(PrioritiesWording.onlyOneAccount(of: provider, in: run.pool))
            }
            // A lista conta com o pool como foi lido da última vez: depois de
            // «Review», com o estado novo.
            let list = PrioritiesList(run.listing, provider: provider)
            run.show(list)
            guard let steps = await list.choice(),
                let writes = run.listing.priorityWrites(of: provider, steps: steps), !writes.isEmpty
            else { return .closed }
            let plan = ChangePlan(
                action: .changePriorities,
                title: PrioritiesWording.title(of: provider, in: run.pool),
                writingStep: PrioritiesWording.writingStep,
                changes: writes.map { RequestedChange($0.credentialName, priority: $0.to) },
                approvedIn: .prioritiesList)
            switch await run.apply(plan) {
            case .review: continue
            case .closed: return .closed
            case .stopped(let stop): return .stopped(stop)
            case .finished(let outcome):
                return .result(PrioritiesWording.result(of: outcome, for: provider, in: run.pool))
            }
        }
    }
}
