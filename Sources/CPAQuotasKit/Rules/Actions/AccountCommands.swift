/// Um comando do menu da conta: uma ação com efeito que uma conta pode receber
/// num pool. A ordem em que o menu os mostra é a de `AccountCommands.commands`.
public enum AccountCommand: Hashable, Sendable {
    case reauthenticate
    case disable
    case enable
    case changePriorities
}

/// Uma razão que vale para o pool inteiro: todos os comandos de todas as contas
/// desse pool ficam indisponíveis, e o menu mostra-a uma só vez. Quando o pool
/// tem mais de uma, vale a do seu estado, que já se vê na faixa, antes da da
/// versão.
public enum PoolUnavailability: Hashable, Sendable {
    /// O pool deixou de responder.
    case unreachable
    /// O pool está sem acesso. Não mostra contas, por isso não tem menu da conta.
    case noAccess
    /// Nenhuma leitura disse nada deste pool.
    case notRead
    /// O pool tem uma conta ilegível: não foram lidas todas as contas.
    case incomplete
    /// O pool de versão desconhecida. Só aparece quando é a única razão.
    case unknownVersion

    /// A razão tal como o menu da conta a escreve. `nil` onde não há menu da
    /// conta para a mostrar: a razão desse pool está na faixa.
    public func text(in pool: Pool) -> String? {
        switch self {
        case .unreachable: "\(pool.name) unreachable"
        case .incomplete: "\(pool.name) incomplete"
        case .unknownVersion: "Unknown CLIProxyAPI version in \(pool.name)"
        case .noAccess, .notRead: nil
        }
    }
}

/// Uma razão que vale só para essa conta, ou só para um comando dela: o menu
/// mostra-a por baixo do comando.
public enum AccountUnavailability: Hashable, Sendable {
    /// O pool corre uma versão abaixo da mínima do provider para reautenticar.
    case requiresVersion(CPAVersion)
    /// O `name` da conta aparece repetido no pool: não se sabe em que credencial
    /// se escreve. Em «Change Priorities…», a repetida pode ser outra conta do
    /// mesmo provider.
    case duplicateAccount
    /// A conta mostrada já não está no pool. Só se descobre na leitura do gesto.
    case accountNotFound

    /// A razão tal como o menu da conta a escreve. `nil` onde não é o menu da
    /// conta que a diz: a conta que já não está no pool tem o seu texto na
    /// janela da ação.
    public func text(in pool: Pool) -> String? {
        switch self {
        case .requiresVersion(let version): "Requires CLIProxyAPI \(version) in \(pool.name)"
        case .duplicateAccount: "Duplicate account in \(pool.name)"
        case .accountNotFound: nil
        }
    }
}

/// Porque é que um comando está indisponível.
public enum Unavailability: Hashable, Sendable {
    case pool(PoolUnavailability)
    case account(AccountUnavailability)

    /// A razão vale para o pool inteiro: o menu mostra-a uma só vez, no fim.
    public var holdsForWholePool: Bool {
        switch self {
        case .pool: true
        case .account: false
        }
    }

    /// A razão tal como o menu da conta a escreve.
    public func text(in pool: Pool) -> String? {
        switch self {
        case .pool(let reason): reason.text(in: pool)
        case .account(let reason): reason.text(in: pool)
        }
    }
}

/// Um comando que a conta pode receber, disponível ou não.
public struct OfferedCommand: Hashable, Sendable {
    public let command: AccountCommand
    /// `nil` quando o comando está disponível.
    public let unavailability: Unavailability?

    public var isAvailable: Bool { unavailability == nil }
}

/// O que o menu da conta mostra a uma conta num pool: os comandos que ela pode
/// receber, a razão do pool quando a há, e os pools que ficaram por ler.
public struct AccountCommands: Hashable, Sendable {
    /// O pool alvo.
    public let pool: Pool
    /// Os comandos que a conta pode receber, pela ordem do menu.
    public let commands: [OfferedCommand]
    /// A razão que deixa todos os comandos indisponíveis, quando vale para o pool
    /// inteiro. Com ela, cada comando traz a mesma razão.
    public let poolReason: PoolUnavailability?
    /// Os outros pools que ficaram por ler, pela ordem fixa dos pools. Não travam
    /// as ações no pool alvo: a lista dos pools onde a conta existe pode estar
    /// incompleta.
    public let unreadPools: [Pool]

    /// O comando, se a conta o pode receber.
    public func offered(_ command: AccountCommand) -> OfferedCommand? {
        commands.first { $0.command == command }
    }
}

extension Provider {
    /// A versão mínima do CLIProxyAPI que aponta o início de sessão a uma conta
    /// deste provider.
    public var minimumReauthenticationVersion: CPAVersion {
        switch self {
        case .codex: CPAVersion(major: 8, minor: 0, patch: 48)
        case .claude: CPAVersion(major: 8, minor: 0, patch: 53)
        }
    }
}

extension RefreshState {
    /// Os comandos que a conta pode receber no seu pool, pelo que a loja tem: é o
    /// que o menu da conta mostra. Um pool que deixou de responder conserva a
    /// última leitura, e é dela que saem os comandos, todos indisponíveis.
    public func commands(for account: Account) -> AccountCommands {
        AccountCommands(for: account, in: pools.mapValues { PoolAsRead(status: $0.status, listing: $0.lastReading) })
    }
}

extension Refresh {
    /// Os comandos que a conta pode receber no seu pool, pelo que esta consulta
    /// leu: é a pergunta de uma ação depois do gesto. Numa consulta falhada
    /// nenhum pool foi lido.
    public func commands(for account: Account) -> AccountCommands {
        AccountCommands(for: account, in: reads.mapValues { PoolAsRead(status: $0.status, listing: $0.listing) })
    }
}

/// Um pool tal como a regra o recebe: como foi lido e o que se sabe das suas contas.
struct PoolAsRead {
    let status: PoolReadStatus
    let listing: PoolListing?

    /// A leitura trouxe contas deste pool: foi lido, no todo ou em parte.
    var wasRead: Bool {
        switch status {
        case .read, .partial: true
        case .unreachable, .noAccess: false
        }
    }
}

extension AccountCommands {
    /// - Parameter pools: os pools de que uma leitura disse alguma coisa.
    init(for account: Account, in pools: [Pool: PoolAsRead]) {
        let target = pools[account.pool]
        let listing = target?.listing
        let credentials = listing?.accounts.filter { $0.credentialName == account.credentialName } ?? []
        // O estado que conta é o que o pool diz agora; sem uma só credencial, fica
        // o da conta mostrada, e nenhum comando fica disponível.
        let current = credentials.count == 1 ? credentials[0] : account
        let poolReason = Self.poolReason(of: target)

        var offered: [AccountCommand] = []
        if current.state.awaitsReauthentication { offered.append(.reauthenticate) }
        offered.append(current.state == .disabled ? .enable : .disable)
        let sameProvider = listing?.accounts.filter { $0.provider == current.provider } ?? []
        if sameProvider.count >= 2 { offered.append(.changePriorities) }

        self.pool = account.pool
        self.poolReason = poolReason
        self.commands = offered.map { command in
            if let poolReason { return OfferedCommand(command: command, unavailability: .pool(poolReason)) }
            guard let listing, credentials.count == 1 else {
                // Sem credencial, a conta já não está no pool; com mais de uma, o
                // `name` está repetido.
                let reason: AccountUnavailability = credentials.isEmpty ? .accountNotFound : .duplicateAccount
                return OfferedCommand(command: command, unavailability: .account(reason))
            }
            let reason = Self.accountReason(of: command, for: current, among: sameProvider, in: listing)
            return OfferedCommand(command: command, unavailability: reason.map(Unavailability.account))
        }
        self.unreadPools = Pool.allCases.filter { $0 != account.pool && pools[$0]?.wasRead != true }
    }

    /// A razão que vale para o pool inteiro, pela precedência: a do estado do
    /// pool, que já se vê na faixa, antes da da versão.
    private static func poolReason(of pool: PoolAsRead?) -> PoolUnavailability? {
        guard let pool else { return .notRead }
        switch pool.status {
        case .unreachable: return .unreachable
        case .noAccess: return .noAccess
        case .read, .partial: break
        }
        guard let listing = pool.listing else { return .notRead }
        // Uma conta de estado desconhecido também deixa o pool `partial`, e não
        // trava as ações: só a conta ilegível o faz.
        if listing.unreadableAccountCount > 0 { return .incomplete }
        if listing.unknownVersion { return .unknownVersion }
        return nil
    }

    /// A razão que vale só para este comando desta conta, num pool lido por inteiro.
    private static func accountReason(
        of command: AccountCommand,
        for account: Account,
        among sameProvider: [Account],
        in listing: PoolListing
    ) -> AccountUnavailability? {
        switch command {
        case .disable, .enable:
            return nil
        case .changePriorities:
            // A mudança escreve em todas as contas do provider: cada uma tem de ser
            // uma só credencial do pool. Vêm todas da listagem, por isso a que não
            // é uma só está repetida.
            let allSingle = sameProvider.allSatisfy { listing.hasSingleCredential($0.credentialName) }
            return allSingle ? nil : .duplicateAccount
        case .reauthenticate:
            let minimum = account.provider.minimumReauthenticationVersion
            guard let version = listing.version, version < minimum else { return nil }
            return .requiresVersion(minimum)
        }
    }
}

extension PoolListing {
    /// O `name` é o de uma só credencial deste pool. É o alvo de uma ação com
    /// efeito: repetido ou em falta, não se sabe em que conta se escreve.
    func hasSingleCredential(_ name: CredentialName) -> Bool {
        accounts.filter { $0.credentialName == name }.count == 1
    }
}

extension AccountState {
    /// A conta a reautenticar: não desativada, com o token expirado ou a precisar
    /// de nova autenticação. Uma conta tem um só estado, por isso a desativada
    /// nunca o é.
    fileprivate var awaitsReauthentication: Bool {
        switch self {
        case .tokenExpired, .needsReauthentication: true
        case .disabled, .unavailable, .error, .active, .unknown: false
        }
    }
}
