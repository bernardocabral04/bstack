import Foundation

/// Uma ação em curso, tal como o seu lugar a vê: o que a leitura do gesto
/// mostrou e o caminho comum que o condutor lhe dá.
@MainActor
public final class ActionRun {
    public let command: AccountCommand
    /// A conta alvo, como o pool a deu na última leitura.
    public private(set) var account: Account
    /// O pool alvo, como foi lido da última vez: é dele que sai o que a
    /// confirmação mostra.
    public private(set) var listing: PoolListing
    /// Os pools como estavam antes de escrever: a leitura do gesto, com o pool
    /// alvo acertado pela leitura antes da escrita.
    public private(set) var before: [Pool: PoolRead]
    /// Se a conta ainda pode receber o comando. Deixa de poder quando o estado
    /// mudou entre o painel e a leitura: a conta já está desativada, ou já não
    /// precisa de reautenticar. O que a janela diz então é da ação.
    public private(set) var isStillOffered: Bool
    /// O relógio, para a espera de uma ação.
    public let clock: any StoreClock
    /// O registo de alterações, para a ação que regista só o desfecho.
    public let changeLog: any ChangeLog
    /// A escuta do retorno do início de sessão; `nil` enquanto ninguém escuta.
    public let listener: (any LoopbackListener)?

    private unowned let driver: ActionDriver

    init(
        command: AccountCommand, target: TargetReading.Read, before: [Pool: PoolRead], seams: ActionSeams,
        driver: ActionDriver
    ) {
        self.command = command
        self.account = target.account
        self.listing = target.listing
        self.isStillOffered = target.isOffered
        self.before = before
        self.clock = seams.clock
        self.changeLog = seams.changeLog
        self.listener = seams.listener
        self.driver = driver
    }

    /// O pool alvo.
    public var pool: Pool { account.pool }

    /// Os outros pools que ficaram por ler depois do gesto, pela ordem fixa dos
    /// pools. Não travam a ação: a lista dos pools onde a conta existe pode
    /// estar incompleta, e a confirmação di-lo.
    public var unreadPools: [Pool] {
        Pool.allCases.filter { $0 != pool && before[$0]?.listing == nil }
    }

    /// Mostra na janela o ecrã do lugar: a confirmação, a lista das
    /// prioridades, a espera do início de sessão.
    public func show(_ model: any ActionSlotModel) {
        driver.show(model, for: command)
    }

    /// Envia ao pool alvo um pedido que é só desta ação, como os do início de
    /// sessão, com a chave de gestão e o corte. Vai sempre para o pool alvo, e
    /// só pelas rotas de `ActionRoute`: um lugar não tem como falar com outro
    /// pool. As escritas em `disabled` e `priority` não saem por aqui: só o
    /// caminho comum as faz, por `apply`, com a releitura, a intenção no registo
    /// e a verificação.
    public func send(
        _ route: ActionRoute, query: [URLQueryItem] = [], fields: [String: any Sendable]? = nil
    ) async -> ActionAnswer {
        guard !route.writesCredentials else { return .notSent }
        return await driver.requests.send(route, to: pool, query: query, fields: fields)
    }

    /// Aplica a alteração pelo caminho comum: volta a ler o pool alvo e recusa
    /// se as contas do provider da ação mudaram desde o ecrã onde o utilizador
    /// aprovou a alteração (`ApprovedIn`), regista a intenção, escreve, volta a ler os
    /// pools e, se a alteração não se confirmar, repõe o que a ação pode ter
    /// deixado (ADR 0021).
    public func apply(_ plan: ChangePlan) async -> ChangeAttempt {
        await driver.apply(plan, in: self)
    }

    /// Volta a ler os pools e compara-os com o que estava antes. É a
    /// verificação de uma ação que não passa por `apply`, como a
    /// reautenticação: sem nada pedido, o alvo confirma-se por `disabled` e
    /// `priority` não terem mudado.
    ///
    /// Com o pool alvo lido, `listing` passa a ser a releitura e `account` a
    /// conta nela, quando é uma só credencial; por ler, ficam os de antes. A
    /// base da comparação, `before`, não muda: cada verificação compara com o
    /// que estava antes da ação.
    public func verify(requested: [RequestedChange] = []) async -> PoolsComparison {
        let (comparison, after) = await driver.compareAfterReading(requested: requested, in: self)
        if let now = after[pool]?.listing {
            let credentials = now.accounts.filter { $0.credentialName == account.credentialName }
            if credentials.count == 1 { account = credentials[0] }
            listing = now
        }
        return comparison
    }

    /// O pool alvo foi lido outra vez: a ação passa a contar com o que ele tem agora.
    func update(_ target: TargetReading.Read, as read: PoolRead) {
        account = target.account
        listing = target.listing
        isStillOffered = target.isOffered
        before[pool] = read
    }
}

/// O que uma leitura do pool alvo diz a uma ação.
enum TargetReading {
    /// A ação não pode seguir.
    case stop(ActionStop)
    case read(Read)

    struct Read {
        /// A conta alvo, como o pool a deu.
        let account: Account
        let listing: PoolListing
        /// Se a conta ainda pode receber o comando.
        let isOffered: Bool
    }

    /// - Parameters:
    ///   - attempt: o que a leitura do pool alvo deu.
    ///   - shown: a conta em que o gesto nasceu. O alvo é o seu `name` no pool.
    init(_ attempt: PoolReadAttempt, of shown: Account, for command: AccountCommand) {
        let pool = shown.pool
        let status: PoolReadStatus
        let listing: PoolListing
        switch attempt {
        case .failed:
            self = .stop(.targetUnreachable(pool))
            return
        case .noAccess(let reason):
            self = .stop(.targetNoAccess(pool, reason))
            return
        case .read(let read): (status, listing) = (.read, read)
        case .partial(let read): (status, listing) = (.partial, read)
        }
        let commands = AccountCommands(for: shown, in: [pool: PoolAsRead(status: status, listing: listing)])
        if let reason = commands.poolReason {
            self = .stop(.unavailable(.pool(reason), in: pool))
            return
        }
        let credentials = listing.accounts.filter { $0.credentialName == shown.credentialName }
        guard let account = credentials.first else {
            self = .stop(.accountNotFound(shown))
            return
        }
        guard credentials.count == 1 else {
            self = .stop(.unavailable(.account(.duplicateAccount), in: pool))
            return
        }
        let offer = commands.offered(command)
        if let reason = offer?.unavailability {
            self = .stop(.unavailable(reason, in: pool))
            return
        }
        self = .read(Read(account: account, listing: listing, isOffered: offer != nil))
    }
}

extension Refresh {
    /// O que esta consulta deu de um pool, como a leitura desse pool sozinho o diria.
    func attempt(of pool: Pool) -> PoolReadAttempt {
        switch self {
        case .failed(_, let attempts):
            return attempts[pool] ?? .failed(.noConnection)
        case .succeeded(let reads):
            switch reads[pool] {
            case .read(let listing): return .read(listing)
            case .partial(let listing): return .partial(listing)
            case .noAccess(let reason): return .noAccess(reason)
            case .unreachable(let noAnswer): return .failed(noAnswer)
            case nil: return .failed(.noConnection)
            }
        }
    }
}

extension PoolListing {
    /// O que mudou nas contas do provider deste pool para o que ele tem agora,
    /// no que o ecrã onde o utilizador aprovou a alteração mostra: as contas que
    /// existem, o estado e a prioridade de cada uma. Não olha para as contas de
    /// outros providers, nem para medições e pausas, que mudam sozinhas.
    func changes(to now: PoolListing, of provider: Provider) -> [TargetChange] {
        let shown = accounts.filter { $0.provider == provider }
        let current = now.accounts.filter { $0.provider == provider }
        let was = Dictionary(grouping: shown, by: \.credentialName)
        let isNow = Dictionary(grouping: current, by: \.credentialName)
        var changes: [TargetChange] = []
        // Pela ordem em que o pool as tinha, e depois as que chegaram.
        var seen: Set<CredentialName> = []
        for account in shown where seen.insert(account.credentialName).inserted {
            let before = was[account.credentialName] ?? []
            let after = isNow[account.credentialName] ?? []
            if after.count < before.count { changes.append(.left(account)) }
            if after.count > before.count, let joined = after.last { changes.append(.joined(joined)) }
            guard before.count == after.count else { continue }
            for (old, new) in zip(before, after) {
                if old.state != new.state { changes.append(.state(new, was: old.state)) }
                if old.priority != new.priority { changes.append(.priority(new, was: old.priority)) }
            }
        }
        for account in current where seen.insert(account.credentialName).inserted {
            changes.append(.joined(account))
        }
        return changes
    }
}
