import Foundation

/// O que o painel mostra do que a loja de estado sabe, a uma hora dada: os pools
/// tal como as regras os dão, a hora da última atualização e a consulta falhada.
/// Não decide nenhum estado: lê o que a loja guarda e o que as regras devolvem.
struct PanelContent: Hashable, Sendable {
    /// A consulta falhada: o motivo e a hora a que falhou.
    struct FailedAttempt: Hashable, Sendable {
        let failure: RefreshFailure
        let at: Date
    }

    /// Os pools de que uma leitura já disse alguma coisa, pela ordem fixa.
    let pools: [ShownPool]
    /// A hora da última consulta bem-sucedida; `nil` enquanto não houver nenhuma.
    let updatedAt: Date?
    /// A última tentativa, quando falhou. Fica até a consulta seguinte correr bem.
    let failedRefresh: FailedAttempt?

    init(pools: [ShownPool], updatedAt: Date?, failedRefresh: FailedAttempt? = nil) {
        self.pools = pools
        self.updatedAt = updatedAt
        self.failedRefresh = failedRefresh
    }

    /// O painel com o que a loja sabe, tal como se mostra à hora dada.
    init(state: RefreshState, at now: Date) {
        pools = state.shownPools(at: now)
        updatedAt = state.lastRefreshAt
        if case .failed(let failure, let at) = state.lastAttempt {
            failedRefresh = FailedAttempt(failure: failure, at: at)
        } else {
            failedRefresh = nil
        }
    }

    /// O pool que o separador escolhido mostra por baixo; `nil` quando nenhuma
    /// leitura disse nada dele, e o separador fica vazio.
    func shown(_ pool: Pool) -> ShownPool? {
        pools.first { $0.pool == pool }
    }

    /// Os três separadores, com o símbolo do que cada pool precisa.
    var tabs: [PoolTab] { PoolTab.tabs(of: pools) }

    /// Sem dados: nunca houve uma consulta bem-sucedida. O painel é pequeno e diz
    /// «No data»; só um pool sem acesso tem faixa, porque a consulta falhada o
    /// regista para a faixa dizer a razão (ADR 0020).
    var hasNoData: Bool { updatedAt == nil }

    /// A consulta falhada que o painel sem dados diz por baixo de «No data»: é o
    /// seu motivo. `nil` quando há dados, e enquanto a primeira consulta não acaba.
    var failureUnderNoData: FailedAttempt? { hasNoData ? failedRefresh : nil }

    /// A consulta falhada que o rodapé diz por cima de «Updated …». A falha diz-se
    /// uma só vez: sem dados já está no corpo do painel, e o rodapé não a repete.
    var failureInFooter: FailedAttempt? { hasNoData ? nil : failedRefresh }
}
