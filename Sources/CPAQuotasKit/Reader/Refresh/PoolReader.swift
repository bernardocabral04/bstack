import Foundation

/// O leitor, tal como a loja de estado e as ações com efeito o veem: é a costura
/// do leitor nos testes da loja.
public protocol PoolReader: Sendable {
    /// Uma consulta: lê os pools.
    /// - Parameter now: a hora da leitura.
    func refresh(at now: Date) async -> Refresh

    /// Lê um só pool: a leitura do pool alvo de uma ação com efeito.
    func read(_ pool: Pool, at now: Date) async -> PoolReadAttempt
}
