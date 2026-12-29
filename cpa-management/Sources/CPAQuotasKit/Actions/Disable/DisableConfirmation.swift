import Foundation

/// O que a confirmação de desativar ou de reativar uma conta mostra: o alvo e o
/// impacto, e os botões. Vale só para essa alteração: cada confirmação nova sai
/// do que o pool tem nessa altura.
public struct DisableConfirmation: Hashable, Sendable {
    /// O que se confirma: `.disable` ou `.enable`.
    public let command: AccountCommand
    /// «Disable Claude · w…@example.com in Work?».
    public let title: String
    /// O impacto, em frases curtas e completas.
    public let impact: String
    /// Os outros pools que ficaram por ler. `nil` quando foram todos lidos.
    public let unreadPools: String?
    /// O aviso destacado: depois da ação, nenhuma conta desse provider pode
    /// servir no pool. Não impede desativar.
    public let warning: String?
    /// O botão que aplica: «Disable» ou «Enable».
    public let confirmTitle: String

    /// O botão que aplica tem o texto na cor da ação destrutiva: o que desativa.
    public var isDestructive: Bool { command == .disable }

    /// - Parameters:
    ///   - command: o que o gesto pediu, `.disable` ou `.enable`. A confirmação
    ///     nunca pede o contrário: quem a mostra só o faz com a conta ainda por
    ///     mudar.
    ///   - account: a conta alvo, como o pool a deu na última leitura.
    ///   - listings: os pools lidos, o alvo incluído.
    ///   - unreadPools: os outros pools que ficaram por ler.
    ///   - now: a hora a que a confirmação se mostra, para a quota restante.
    public init(
        _ command: AccountCommand, for account: Account, among listings: [PoolListing], unreadPools: [Pool],
        at now: Date
    ) {
        // A conta partilhada mostra em cada pool a medição mais recente de todos.
        let listings = SharedReadings.applied(to: listings)
        self.command = command
        title = DisableWording.confirmationTitle(command, on: account)
        confirmTitle = DisableWording.confirmTitle(command)
        self.unreadPools = ActionWording.unreadPools(unreadPools)
        switch command {
        case .enable:
            impact = DisableWording.enableImpact(on: account)
            warning = nil
        default:
            let target = listings.first { $0.pool == account.pool }
            // Uma conta conta uma vez no pool, mesmo com o `name` repetido.
            var seen: Set<CredentialName> = [account.credentialName]
            let others = (target?.orderedAccounts(of: account.provider) ?? [])
                .filter { seen.insert($0.credentialName).inserted }
            let serving = others.filter(\.state.canServe)
            // Uma conta desativada não conta: foi posta de parte. Uma de estado
            // desconhecido conta como conta que não pode servir.
            let cannotServe = others.filter { !$0.state.canServe && $0.state != .disabled }
            let sharedIn = Pool.allCases.filter { pool in
                pool != account.pool
                    && listings.contains { listing in
                        listing.pool == pool
                            && listing.accounts.contains {
                                $0.provider == account.provider && $0.credentialName == account.credentialName
                            }
                    }
            }
            impact = DisableWording.disableImpact(
                on: account, serving: serving.map { ($0, $0.generalSevenDayWindow(at: now)?.remainingPercent) },
                cannotServe: cannotServe, sharedIn: sharedIn)
            warning = serving.isEmpty ? DisableWording.warning(account.provider, in: account.pool) : nil
        }
    }
}
