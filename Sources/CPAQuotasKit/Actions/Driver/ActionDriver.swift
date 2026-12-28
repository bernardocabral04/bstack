import Foundation
import Observation

/// O condutor das ações com efeito: leva cada ação da leitura à reposição.
///
/// Uma ação só começa por um gesto: nada aqui altera o CPA por si, e não há
/// autorização que fique a valer para a alteração seguinte. Só corre uma de cada
/// vez. Depois do gesto lê os pools; imediatamente antes de escrever volta
/// a ler o pool alvo e recusa se as contas do provider da ação mudaram; regista
/// a intenção, escreve, volta a ler os pools e só dá a ação por feita
/// quando o alvo mudou como pedido e nenhum outro pool, lido antes e depois,
/// mudou. Se a alteração falhar ou não se confirmar, volta a escrever o valor
/// registado de cada campo que a leitura de verificação mostra com o valor
/// pedido; um campo com outro valor fica como está, e sem o pool alvo lido
/// depois da escrita nada se repõe (ADR 0021).
///
/// As leituras passam pela loja de estado, e por isso pelo mesmo leitor: as
/// retenções de um pool sem acesso valem também aqui. As suas costuras são o
/// transporte HTTP, o Keychain, o relógio, o registo de alterações e a escuta em
/// localhost.
@MainActor
@Observable
public final class ActionDriver {
    /// O que a janela da ação mostra. `nil` quando não há ação: a janela está fechada.
    public private(set) var phase: ActionPhase?

    /// Chamado quando uma ação começa: é a hora de a janela da ação aparecer.
    @ObservationIgnored public var onStart: (@MainActor () -> Void)?
    /// Chamado quando a ação acaba e a janela se fecha.
    @ObservationIgnored public var onClose: (@MainActor () -> Void)?

    @ObservationIgnored private let store: StateStore
    @ObservationIgnored private let seams: ActionSeams
    @ObservationIgnored private let slots: ActionSlots
    @ObservationIgnored let requests: ActionRequests

    /// O gesto que começou a ação em curso: «Try Again» recomeça por ele.
    @ObservationIgnored private var gesture: (command: AccountCommand, account: Account)?
    /// Quem espera pelo gesto do utilizador na recusa por o estado ter mudado.
    @ObservationIgnored private var awaitingReview: CheckedContinuation<Bool, Never>?
    /// Quem espera pelo gesto do utilizador na ação interrompida.
    @ObservationIgnored private var awaitingDecision: CheckedContinuation<InterruptedDecision, Never>?

    public init(store: StateStore, seams: ActionSeams, slots: ActionSlots = ActionSlots()) {
        self.store = store
        self.seams = seams
        self.slots = slots
        self.requests = ActionRequests(reader: seams.reader, clock: seams.clock)
    }

    /// Os comandos que a app oferece: os que algum lugar conduz.
    public var commands: Set<AccountCommand> { slots.commands }

    // MARK: - Os gestos

    /// O gesto que começa uma ação: um comando do menu da conta.
    /// - Returns: `false` quando a ação não começou: já há uma, ou nenhum
    ///   lugar conduz o comando. Só corre uma ação de cada vez.
    @discardableResult
    public func start(_ command: AccountCommand, on account: Account) -> Bool {
        guard phase == nil, let slot = slots.slot(for: command) else { return false }
        gesture = (command, account)
        phase = .reading(account.pool)
        onStart?()
        Task { await self.run(command, on: account, with: slot) }
        return true
    }

    /// «Cancel», «Done» ou o fecho da janela. Enquanto a ação corre não faz
    /// nada: a janela só fecha por um gesto, e nunca a meio.
    public func close() {
        switch phase {
        case nil, .reading, .steps:
            return
        case .slot(_, let model):
            // É o lugar que acaba a ação: o condutor fecha quando ele devolver.
            model.cancel()
        case .changed:
            answerReview(false)
        case .interrupted:
            // Nenhum dos dois gestos é automático: fechar a janela não decide.
            return
        case .interruptedNotRead, .stopped, .result:
            finish()
        }
    }

    /// «Review», na recusa por o estado ter mudado: volta à confirmação, à
    /// lista das prioridades ou à janela da ação interrompida, com o estado novo.
    public func review() {
        guard case .changed = phase else { return }
        answerReview(true)
    }

    /// «Try Again», num resultado que o oferece: recomeça do princípio, pela
    /// leitura dos pools.
    public func tryAgain() {
        guard case .result(let result) = phase, result.offersTryAgain, let gesture else { return }
        phase = nil
        start(gesture.command, on: gesture.account)
    }

    // MARK: - A ação interrompida

    /// O arranque: se o registo de alterações tem uma ação interrompida, a
    /// janela da ação abre por si, lê o pool alvo e mostra o estado de agora e o
    /// de antes. Não escreve nada no pool sem o gesto. Uma ação interrompida com
    /// uma ação posterior no mesmo pool no registo, com ou sem desfecho e
    /// reautenticações incluídas, fecha-se no registo, ultrapassada, sem mexer no
    /// pool, porque o estado de antes dela podia desfazer a posterior (asks 25 e
    /// 32). Das que sobram, só a mais recente se oferece; as outras, uma por
    /// pool, ficam sem desfecho e abrem nos arranques seguintes, uma de cada vez,
    /// da mais recente para a mais antiga (ask 27). An action in a pool that is no
    /// longer configured is not offered and does not hide the others: it stays in
    /// the log, and is offered again if the pool comes back. Com o pool alvo sem resposta,
    /// sem acesso ou lido só em parte, a janela diz que houve uma ação
    /// interrompida e que nada se escreveu, e a ação fica por rever no arranque
    /// seguinte.
    /// - Returns: `false` quando não abriu: não há ação interrompida por rever, o
    ///   registo não se consegue ler, ou já há uma ação aberta.
    @discardableResult
    public func openInterruptedAction() -> Bool {
        guard phase == nil, let entries = try? seams.changeLog.entries() else { return false }
        var poolsWithALaterAction: Set<Pool> = []
        var superseded: [ChangeLogEntry] = []
        var offered: ChangeLogEntry?
        // Do fim para o princípio: cada entrada já sabe se há uma posterior no
        // seu pool.
        for entry in entries.reversed() {
            defer { poolsWithALaterAction.insert(entry.pool) }
            guard entry.isInterruptedAction else { continue }
            if poolsWithALaterAction.contains(entry.pool) {
                superseded.append(entry)
            } else if offered == nil, Pool.allCases.contains(entry.pool) {
                offered = entry
            }
        }
        // Um desfecho que não fique escrito deixa a ultrapassada por fechar: o
        // arranque seguinte volta a tentá-lo, e ela nunca se oferece.
        for older in superseded.reversed() {
            try? seams.changeLog.recordOutcome(ChangeLogOutcome(.superseded, at: seams.clock.now), of: older.id)
        }
        guard let entry = offered else { return false }
        phase = .reading(entry.pool)
        onStart?()
        Task { await self.reviewInterrupted(entry) }
        return true
    }

    /// «Keep As Is»: aceita o estado em que o pool ficou e fecha a ação no
    /// registo de alterações. Não escreve nada no pool.
    public func keepAsIs() {
        guard case .interrupted = phase else { return }
        answerDecision(.keep)
    }

    /// «Restore Previous State»: repõe pelo caminho comum, com os passos e o
    /// resultado de qualquer ação. Sem nada a repor, não faz nada.
    public func restorePreviousState() {
        guard case .interrupted(let interrupted) = phase, interrupted.canRestore else { return }
        answerDecision(.restore)
    }

    private enum InterruptedDecision {
        case keep, restore
    }

    private func reviewInterrupted(_ entry: ChangeLogEntry) async {
        let pool = entry.pool
        // A leitura dos pools, para mostrar o pool alvo como está agora.
        var read = await store.refreshForAction()
        while true {
            let attempt = read.attempt(of: pool)
            let listing: PoolListing
            // Sem o pool alvo lido, a janela diz que houve uma ação interrompida
            // e porque não a pode mostrar; sem desfecho, a ação fica por rever.
            func notRead(_ stop: ActionStop) {
                phase = .interruptedNotRead(InterruptedActionNotRead(entry, stop: stop, readAt: seams.clock.now))
            }
            switch attempt {
            case .failed:
                notRead(.targetUnreachable(pool))
                return
            case .noAccess(let reason):
                notRead(.targetNoAccess(pool, reason))
                return
            case .read(let read), .partial(let read):
                // Com contas por ler, os quadros podiam dar por saída uma conta
                // que só não se leu: a ação fica para o arranque seguinte. Uma
                // conta de estado desconhecido não trava as outras.
                guard read.unreadableAccountCount == 0 else {
                    notRead(.unavailable(.pool(.incomplete), in: pool))
                    return
                }
                listing = read
            }
            let interrupted = InterruptedAction(entry, now: listing, readAt: seams.clock.now)
            phase = .interrupted(interrupted)
            let decision = await withCheckedContinuation { awaitingDecision = $0 }

            if decision == .keep {
                do {
                    try seams.changeLog.recordOutcome(ChangeLogOutcome(.kept, at: seams.clock.now), of: entry.id)
                    finish()
                } catch {
                    phase = .stopped(.changeLogNotSaved(pool))
                }
                return
            }
            // Sem nada a repor, o gesto não se oferece: a janela fica como estava.
            guard let restore = interrupted.restore else { continue }
            // A reposição é uma ação: a conta tem de a poder receber agora, e as
            // leituras dela começam depois do gesto. A base da comparação dos
            // outros pools é esta leitura; o pool alvo confirma-se contra o que
            // a janela mostrou, imediatamente antes de escrever.
            phase = .reading(pool)
            read = await store.refreshForAction()
            let run: ActionRun
            switch TargetReading(attempt, of: restore.account, for: restore.command) {
            case .stop(let stop):
                phase = .stopped(stop)
                return
            case .read(let target):
                run = ActionRun(command: restore.command, target: target, before: read.reads, seams: seams, driver: self)
            }
            switch await apply(restore.plan(resuming: entry), in: run) {
            case .review:
                // O pool mudou desde que a janela o mostrou: volta a lê-lo e a
                // mostrá-lo como está.
                read = await store.refreshForAction()
            case .closed:
                finish()
                return
            case .stopped(let stop):
                phase = .stopped(stop)
                return
            case .finished(let outcome):
                phase = .result(restore.result(of: outcome))
                return
            }
        }
    }

    private func answerDecision(_ decision: InterruptedDecision) {
        let waiting = awaitingDecision
        awaitingDecision = nil
        waiting?.resume(returning: decision)
    }

    // MARK: - O percurso

    private func run(_ command: AccountCommand, on shown: Account, with slot: any ActionSlot) async {
        // A leitura dos pools, depois do gesto: corre sempre, à espera de
        // uma consulta em curso e sem a regra dos 10 s.
        let read = await store.refreshForAction()
        let end: ActionEnd
        switch TargetReading(read.attempt(of: shown.pool), of: shown, for: command) {
        case .stop(let stop):
            end = .stopped(stop)
        case .read(let target):
            let run = ActionRun(command: command, target: target, before: read.reads, seams: seams, driver: self)
            end = await slot.run(command, in: run)
        }
        switch end {
        case .closed: finish()
        case .stopped(let stop): phase = .stopped(stop)
        case .result(let result): phase = .result(result)
        }
    }

    func show(_ model: any ActionSlotModel, for command: AccountCommand) {
        phase = .slot(command, model)
    }

    func apply(_ plan: ChangePlan, in run: ActionRun) async -> ChangeAttempt {
        let pool = run.pool
        var steps = ActionSteps(title: plan.title, steps: [])
        func begin(_ kind: ActionStep.Kind) {
            for index in steps.steps.indices { steps.steps[index].isDone = true }
            steps.steps.append(ActionStep(kind))
            phase = .steps(steps)
        }

        // Imediatamente antes de escrever: as contas do provider da ação no pool
        // alvo ainda são as que a confirmação, ou a lista, mostrou? Uma mudança
        // noutro provider desse pool não trava a ação: entra no que estava
        // antes, e a verificação conta-a como estava.
        begin(.targetUnchanged(pool, since: plan.approvedIn))
        let confirmed = run.listing
        let attempt = await store.readForAction(pool)
        switch TargetReading(attempt, of: run.account, for: run.command) {
        case .stop(let stop):
            return .stopped(stop)
        case .read(let target):
            run.update(target, as: PoolRead(attempt))
        }
        let changes = confirmed.changes(to: run.listing, of: run.account.provider)
        guard changes.isEmpty else {
            phase = .changed(ChangedSinceConfirmed(pool: pool, changes: changes, since: plan.approvedIn))
            let reviews = await withCheckedContinuation { awaitingReview = $0 }
            return reviews ? .review : .closed
        }

        // O que estava antes, de cada conta em que se vai escrever. Uma conta
        // que não é uma só credencial do pool não tem alvo.
        var recorded: [(change: RequestedChange, was: Account)] = []
        for change in plan.changes {
            let credentials = run.listing.accounts.filter { $0.credentialName == change.credentialName }
            guard credentials.count == 1 else {
                return .stopped(
                    credentials.isEmpty
                        ? .accountNotFound(run.account) : .unavailable(.account(.duplicateAccount), in: pool))
            }
            recorded.append((change, credentials[0]))
        }

        // A intenção fica no registo antes do primeiro pedido de escrita: sem
        // ela não se escreve. A reposição de uma ação interrompida usa a dela,
        // que já lá está: se a app voltar a fechar a meio, a ação continua por
        // rever, com o estado de antes que o registo guarda.
        let intent: ChangeLogEntry.ID
        if let resuming = plan.resuming {
            intent = resuming
        } else {
            let entry = ChangeLogEntry(
                id: UUID(), time: seams.clock.now, pool: pool, provider: run.account.provider, action: plan.action,
                accounts: recorded.map { change, was in
                    ChangeLogAccount(was, after: ChangeLogFields(disabled: change.disabled, priority: change.priority))
                })
            do {
                try seams.changeLog.record(entry)
            } catch {
                return .stopped(.changeLogNotSaved(pool))
            }
            intent = entry.id
        }

        // Escrever. Uma escrita recusada ou sem resposta para as seguintes: o
        // que ficou aplicado só a leitura o diz, e nada se reenvia às cegas.
        begin(.writing(plan.writingStep))
        // De cada escrita enviada fica o que o pool respondeu: uma recusada
        // sabe-se que não foi aplicada.
        var written: [Written] = []
        for record in recorded {
            let answer = await requests.write(record.change, to: pool)
            written.append((record.change, record.was, answer))
            guard answer == .accepted else { break }
        }

        // Verificar: os pools, contra o que estava antes.
        begin(.verifying)
        var settled: Settled
        if plan.resuming == nil {
            settled = await settle(written, requested: plan.changes, in: run, begin: begin)
            // As contas em que a ação pode ter escrito são dela: as outras que
            // mudaram dizem-se no lugar de «Nothing changed.» (ask 29). Uma
            // escrita recusada, ou por enviar, não mudou a sua conta.
            settled.otherAccountsChanged = Self.otherAccountsChanged(
                of: run.account.provider, from: run.before[pool]?.listing, to: settled.lastReading,
                besides: Set(written.filter { !$0.answer.wasNotApplied }.map(\.change.credentialName)))
        } else {
            // A reposição de uma ação interrompida diz os seus textos (ADR 0012).
            settled = await settleResuming(written, requested: plan.changes, in: run, begin: begin)
        }
        let (kind, comparison, stop) = (settled.kind, settled.comparison, settled.stop)

        // O desfecho fecha a ação no registo. Se não ficar escrito, a intenção
        // fica sem desfecho e a app volta a ela no arranque seguinte, como a
        // uma ação interrompida. A de uma ação interrompida diz se o estado
        // anterior ficou reposto.
        let result = plan.resuming == nil ? Self.result(of: kind) : (kind == .done ? .restored : .notRestored)
        try? seams.changeLog.recordOutcome(ChangeLogOutcome(result, at: seams.clock.now), of: intent)

        if let stop { return .stopped(stop) }
        return .finished(
            ChangeOutcome(
                kind: kind,
                unchangedPools: comparison.unchangedPools,
                changedPools: comparison.changedPools,
                unverifiedPools: Pool.allCases.filter {
                    comparison.notReadBefore.contains($0) || comparison.notReadAfter.contains($0)
                },
                lastReading: settled.lastReading,
                leftAsIs: settled.leftAsIs,
                hadUnansweredWrite: written.contains { $0.answer == .noAnswer },
                hadRefusedWrite: written.contains { $0.answer.wasNotApplied || $0.answer == .partial },
                targetNotReadAfter: settled.targetNotReadAfter,
                otherAccountsChanged: settled.otherAccountsChanged,
                wasWrittenBack: settled.wasWrittenBack,
                action: plan.action))
    }

    /// As outras contas do provider da ação no pool alvo que mudaram durante a
    /// ação, como a verificação as compara: as que existem, `disabled` e
    /// `priority`. Como a última leitura as deu; uma que saiu, como estava.
    /// Não usa `PoolListing.changes(to:of:)`, que compara o estado inteiro: um
    /// token que expira durante a ação não é uma mudança que a verificação veja.
    /// - Parameter written: as contas em que a ação pode ter escrito, que ficam de fora.
    private static func otherAccountsChanged(
        of provider: Provider, from before: PoolListing?, to after: PoolListing, besides written: Set<CredentialName>
    ) -> [Account] {
        guard let before else { return [] }
        struct Fields: Hashable {
            var disabled: Bool
            var priority: Int
        }
        func fields(_ accounts: [Account]) -> [Fields: Int] {
            accounts.reduce(into: [:]) { $0[Fields(disabled: $1.state == .disabled, priority: $1.priority), default: 0] += 1 }
        }
        let was = before.accounts.filter { $0.provider == provider && !written.contains($0.credentialName) }
        let isNow = after.accounts.filter { $0.provider == provider && !written.contains($0.credentialName) }
        var changed: [Account] = []
        var seen: Set<CredentialName> = []
        // Pela ordem em que o pool as tinha, e depois as que chegaram.
        for account in was + isNow where seen.insert(account.credentialName).inserted {
            let then = was.filter { $0.credentialName == account.credentialName }
            let now = isNow.filter { $0.credentialName == account.credentialName }
            if fields(then) != fields(now) { changed.append(now.first ?? account) }
        }
        return changed
    }

    /// Como acabou a alteração, depois de escrita: o que se dá ao desfecho.
    private struct Settled {
        var kind: ChangeOutcome.Kind
        /// A última comparação dos pools.
        var comparison: PoolsComparison
        /// O pool alvo na última leitura que o leu.
        var lastReading: PoolListing
        /// O que parou a ação sem nada ter sido aplicado.
        var stop: ActionStop?
        var leftAsIs: [Account] = []
        /// A reposição foi escrita, e o pool alvo não respondeu à leitura depois dela.
        var wasWrittenBack = false
        /// O pool alvo não respondeu à leitura de verificação depois da escrita.
        var targetNotReadAfter = false
        /// As outras contas do provider da ação no pool alvo que mudaram.
        var otherAccountsChanged: [Account] = []
    }

    /// Verifica e, se a alteração não se confirmar, repõe só o que a ação pode
    /// ter deixado (ADR 0021): o campo que a leitura de verificação mostra com
    /// o valor pedido. Um campo com outro valor fica como está; sem o pool alvo
    /// lido depois da escrita, nada se repõe. No pool alvo só contam as contas
    /// do provider da ação: uma mudança noutro provider não a desfaz.
    private func settle(
        _ written: [Written], requested: [RequestedChange], in run: ActionRun, begin: (ActionStep.Kind) -> Void
    ) async -> Settled {
        let pool = run.pool
        let provider = run.account.provider
        let before = Self.scoped(run.before, to: provider, in: pool)
        let after = await store.refreshForAction().reads
        let comparison = PoolsComparison(
            target: pool, requested: requested, before: before, after: Self.scoped(after, to: provider, in: pool))
        // As escritas que podem ter sido aplicadas: as aceites e as que ficaram
        // sem resposta. Uma que o pool recusou não mudou nada: essa conta não se
        // repõe nem conta para dizer como a reposição acabou.
        let applied = written.filter { !$0.answer.wasNotApplied }
        if comparison.isConfirmed {
            return Settled(kind: .done, comparison: comparison, lastReading: after[pool]?.listing ?? run.listing)
        }
        guard !applied.isEmpty else {
            // Nada da ação ficou no pool: não há nada a repor. Se uma conta
            // deixou de ter alvo, é isso que a janela diz.
            let current = after[pool]?.listing
            return Settled(
                kind: .notApplied, comparison: comparison, lastReading: current ?? run.listing,
                stop: current.flatMap { Self.lostTarget(among: written, in: $0, pool: pool) },
                targetNotReadAfter: current == nil)
        }
        // Sem o pool alvo lido depois da escrita, não se sabe o que ficou: a app
        // para, não escreve mais nada e não repõe.
        guard let current = after[pool]?.listing else {
            return Settled(
                kind: .notVerified, comparison: comparison, lastReading: run.listing, targetNotReadAfter: true)
        }

        let review = Self.review(of: applied.reversed(), in: current)
        // Uma escrita sem resposta cuja conta a verificação mostra como estava
        // pode ainda chegar ao serviço.
        let mayStillApply = applied.contains { written in
            written.answer == .noAnswer && review.asRecorded.contains(written.change.credentialName)
        }
        var settled = Settled(kind: .notApplied, comparison: comparison, lastReading: current)
        if review.restores.isEmpty {
            // Nada a escrever. Uma escrita que pode ter sido aplicada numa conta
            // que já não tem alvo não se consegue repor nem verificar.
            if Self.lostTarget(among: applied, in: current, pool: pool) != nil {
                settled.kind = .notRestored
                return settled
            }
        } else {
            begin(.restoring)
            // Um pool sem acesso não recebe nenhum destes pedidos.
            let answers = await write(review.restores, to: pool)
            begin(.verifying)
            let restored = await store.refreshForAction().reads
            settled.comparison = PoolsComparison(
                target: pool, requested: [], before: before, after: Self.scoped(restored, to: provider, in: pool))
            // Uma reposição que saiu toda, sem nenhuma escrita recusada, e o
            // pool alvo por ler depois dela: não se sabe se ficou, e a app não
            // diz que falhou, diz que não verificou. Com uma escrita recusada
            // ou por enviar, a reposição falhou.
            let wasWrittenBack =
                answers.count == review.restores.count && answers.allSatisfy { $0 == .accepted || $0 == .noAnswer }
            guard let restoredListing = restored[pool]?.listing else {
                if wasWrittenBack {
                    settled.kind = .notVerified
                    settled.wasWrittenBack = true
                } else {
                    settled.kind = .notRestored
                }
                return settled
            }
            settled.lastReading = restoredListing
            // A reposição confirma-se pelas contas alteradas: o que outra
            // pessoa mudou no pool não é da ação.
            guard Self.isBack(applied, restoring: review.restores, in: restoredListing, pool: pool) else {
                settled.kind = .notRestored
                return settled
            }
            settled.kind = .restored
        }
        if !review.leftAsIs.isEmpty {
            settled.kind = .leftAsIs
            // Como as diz a última leitura.
            settled.leftAsIs = review.leftAsIs.map { account in
                let now = settled.lastReading.accounts.filter { $0.credentialName == account.credentialName }
                return now.count == 1 ? now[0] : account
            }
        } else if mayStillApply {
            settled.kind = .mayStillBeApplied
        }
        return settled
    }

    /// Verifica a reposição de uma ação interrompida. Não muda com o ADR 0021
    /// (tickets 21 e 37): se não se confirmar, volta a escrever o que estava
    /// antes dela em tudo o que ficou diferente; com o pool alvo por ler, em
    /// tudo o que ela pediu.
    private func settleResuming(
        _ written: [Written], requested: [RequestedChange], in run: ActionRun, begin: (ActionStep.Kind) -> Void
    ) async -> Settled {
        let pool = run.pool
        var after = await store.refreshForAction().reads
        var settled = Settled(
            kind: .notApplied,
            comparison: PoolsComparison(target: pool, requested: requested, before: run.before, after: after),
            lastReading: after[pool]?.listing ?? run.listing)
        let applied = written.filter { !$0.answer.wasNotApplied }
        if settled.comparison.isConfirmed {
            settled.kind = .done
        } else if applied.isEmpty {
            settled.stop = after[pool]?.listing.flatMap { Self.lostTarget(among: written, in: $0, pool: pool) }
        } else {
            let current = after[pool]?.listing
            let changes = Self.restoresResuming(of: applied.reversed(), in: current)
            if changes.isEmpty, let current {
                let lost = Self.lostTarget(among: applied, in: current, pool: pool)
                settled.kind = lost == nil ? .notApplied : .notRestored
            } else {
                begin(.restoring)
                await write(changes, to: pool)
                begin(.verifying)
                after = await store.refreshForAction().reads
                settled.comparison = PoolsComparison(target: pool, requested: [], before: run.before, after: after)
                settled.lastReading = after[pool]?.listing ?? settled.lastReading
                let current = after[pool]?.listing
                let isBack =
                    current.map {
                        Self.lostTarget(among: applied, in: $0, pool: pool) == nil
                            && Self.restoresResuming(of: applied, in: $0).isEmpty
                    } ?? false
                settled.kind = isBack ? .restored : .notRestored
            }
        }
        return settled
    }

    /// Envia as escritas de uma reposição. Uma conta recusada não deixa as
    /// outras por repor; um pool sem acesso para-as todas: repetir uma chave
    /// rejeitada bloquearia o Mac no pool.
    /// - Returns: o que o pool respondeu a cada escrita enviada, pela ordem.
    @discardableResult
    private func write(_ changes: [RequestedChange], to pool: Pool) async -> [ActionRequests.WriteAnswer] {
        var answers: [ActionRequests.WriteAnswer] = []
        for change in changes {
            let answer = await requests.write(change, to: pool)
            answers.append(answer)
            if answer == .noAccess { break }
        }
        return answers
    }

    /// Volta a ler os pools e compara-os com o que estava antes. Devolve
    /// também as leituras, para a ação contar com o pool alvo como ficou.
    func compareAfterReading(
        requested: [RequestedChange], in run: ActionRun
    ) async -> (comparison: PoolsComparison, after: [Pool: PoolRead]) {
        let after = await store.refreshForAction().reads
        return (PoolsComparison(target: run.pool, requested: requested, before: run.before, after: after), after)
    }

    private typealias Written = (change: RequestedChange, was: Account, answer: ActionRequests.WriteAnswer)

    /// O que a verificação diz das contas em que a ação escreveu, campo a campo
    /// (ADR 0021).
    private struct Review {
        /// O que há a escrever: o valor registado de cada campo que a leitura
        /// mostra com o valor pedido.
        var restores: [RequestedChange] = []
        /// As contas com um campo que não tem o valor de antes nem o pedido:
        /// outra mão mudou-o, e a app deixa-o como está. Como a leitura as deu.
        var leftAsIs: [Account] = []
        /// As contas com todos os campos da ação no valor registado.
        var asRecorded: Set<CredentialName> = []
    }

    /// Compara cada campo escrito com o que estava e com o que se pediu. Uma
    /// conta que já não é uma só credencial do pool não tem alvo, e fica fora.
    private static func review(of written: some Sequence<Written>, in current: PoolListing) -> Review {
        var review = Review()
        for (change, was, _) in written {
            let credentials = current.accounts.filter { $0.credentialName == change.credentialName }
            guard credentials.count == 1 else { continue }
            let now = credentials[0]
            var disabled: Bool?
            var priority: Int?
            var changedElsewhere = false
            if let requested = change.disabled {
                let (isNow, wasBefore) = (now.state == .disabled, was.state == .disabled)
                if isNow != wasBefore {
                    if isNow == requested { disabled = wasBefore } else { changedElsewhere = true }
                }
            }
            if let requested = change.priority, now.priority != was.priority {
                if now.priority == requested { priority = was.priority } else { changedElsewhere = true }
            }
            if changedElsewhere { review.leftAsIs.append(now) }
            if disabled != nil || priority != nil {
                review.restores.append(RequestedChange(change.credentialName, disabled: disabled, priority: priority))
            } else if !changedElsewhere {
                review.asRecorded.insert(change.credentialName)
            }
        }
        return review
    }

    /// O estado anterior está reposto e verificado: o pool alvo foi lido, cada
    /// conta em que a ação escreveu é uma só credencial dele, cada campo reposto
    /// tem o valor registado, e nenhum outro ficou com o valor pedido.
    private static func isBack(
        _ written: [Written], restoring restores: [RequestedChange], in current: PoolListing?, pool: Pool
    ) -> Bool {
        guard let current, lostTarget(among: written, in: current, pool: pool) == nil else { return false }
        let isRestored = restores.allSatisfy { restore in
            guard let now = current.accounts.first(where: { $0.credentialName == restore.credentialName }) else {
                return false
            }
            return (restore.disabled.map { (now.state == .disabled) == $0 } ?? true)
                && (restore.priority.map { now.priority == $0 } ?? true)
        }
        return isRestored && review(of: written, in: current).restores.isEmpty
    }

    /// O que há a escrever para repor as contas dadas como estavam, na reposição
    /// de uma ação interrompida.
    /// - Parameter current: o pool alvo como está. Com ele, só entra o que
    ///   ficou diferente do registado: as contas já alteradas. Sem ele não se
    ///   sabe o que ficou, e entra tudo o que a ação pediu a essas contas.
    private static func restoresResuming(
        of written: some Sequence<Written>, in current: PoolListing?
    ) -> [RequestedChange] {
        written.compactMap { change, was, _ in
            let wasDisabled = was.state == .disabled
            var disabled = change.disabled == nil ? nil : wasDisabled
            var priority = change.priority == nil ? nil : was.priority
            if let current {
                let credentials = current.accounts.filter { $0.credentialName == change.credentialName }
                // Uma conta que já não é uma só credencial do pool não tem alvo.
                guard credentials.count == 1 else { return nil }
                if (credentials[0].state == .disabled) == wasDisabled { disabled = nil }
                if credentials[0].priority == was.priority { priority = nil }
            }
            guard disabled != nil || priority != nil else { return nil }
            return RequestedChange(change.credentialName, disabled: disabled, priority: priority)
        }
    }

    /// As leituras com o pool alvo reduzido às contas do provider da ação: a
    /// comparação da verificação não conta outro provider, como a conferência
    /// antes de escrever (ADR 0012).
    private static func scoped(_ reads: [Pool: PoolRead], to provider: Provider, in pool: Pool) -> [Pool: PoolRead] {
        var scoped = reads
        switch reads[pool] {
        case .read(let listing): scoped[pool] = .read(listing.only(provider))
        case .partial(let listing): scoped[pool] = .partial(listing.only(provider))
        case .unreachable, .noAccess, nil: break
        }
        return scoped
    }

    /// A primeira conta escrita que já não é uma só credencial do pool: saiu
    /// dele, ou o seu `name` ficou repetido. Não tem alvo, nem para repor.
    private static func lostTarget(among written: [Written], in current: PoolListing, pool: Pool) -> ActionStop? {
        for (change, was, _) in written {
            let count = current.accounts.count { $0.credentialName == change.credentialName }
            if count == 0 { return .accountNotFound(was) }
            if count > 1 { return .unavailable(.account(.duplicateAccount), in: pool) }
        }
        return nil
    }

    private static func result(of kind: ChangeOutcome.Kind) -> ChangeLogOutcome.Result {
        switch kind {
        case .done: .done
        case .notApplied: .notApplied
        case .restored: .restored
        case .notRestored: .notRestored
        case .notVerified: .notVerified
        // A ação não se fez, e nada da ação ficou por repor.
        case .leftAsIs, .mayStillBeApplied: .notApplied
        }
    }

    private func answerReview(_ reviews: Bool) {
        let waiting = awaitingReview
        awaitingReview = nil
        waiting?.resume(returning: reviews)
    }

    private func finish() {
        phase = nil
        gesture = nil
        onClose?()
    }
}

extension PoolListing {
    /// O pool só com as contas de um provider. Uma conta ilegível não tem
    /// provider que se saiba, e fica de fora: uma de outro provider não desfaz a
    /// ação, e uma da própria ação que fique ilegível sai de `accounts` e é
    /// apanhada como alvo perdido.
    fileprivate func only(_ provider: Provider) -> PoolListing {
        PoolListing(
            pool: pool, version: version, accounts: accounts.filter { $0.provider == provider },
            unreadableAccountCount: 0)
    }
}
