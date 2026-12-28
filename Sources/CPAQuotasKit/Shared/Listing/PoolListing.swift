/// O que a listagem das contas de um pool diz, depois de descodificada: as contas
/// Claude e Codex desse pool, quantas não se conseguiram ler e a versão do
/// CLIProxyAPI que o pool disse.
public struct PoolListing: Hashable, Sendable {
    public let pool: Pool
    /// A versão do CLIProxyAPI. `nil` é a versão desconhecida: o pool não a disse,
    /// ou disse-a numa forma que a app não sabe ler.
    public let version: CPAVersion?
    /// As contas lidas, pela ordem da resposta.
    public let accounts: [Account]
    /// As contas ilegíveis: as que não trazem um campo do contrato. Não têm linha
    /// nem entram em nenhum total; basta uma para o pool ter respondido em parte.
    public let unreadableAccountCount: Int

    public init(pool: Pool, version: CPAVersion?, accounts: [Account], unreadableAccountCount: Int) {
        self.pool = pool
        self.version = version
        self.accounts = accounts
        self.unreadableAccountCount = unreadableAccountCount
    }
}

/// A resposta de um pool à listagem das contas, tal como a app a entende.
public enum ListingAnswer: Hashable, Sendable {
    case listing(PoolListing)
    /// A resposta não é a que a app conhece: não traz `files`.
    case unknownAnswer
}
