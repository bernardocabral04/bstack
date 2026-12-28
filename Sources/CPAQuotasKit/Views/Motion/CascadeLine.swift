import Foundation

/// O lugar de uma linha na cascata de abertura: as linhas com número enchem e
/// contam de cima a baixo, cada uma um pouco depois da anterior. Entram o total
/// de cada provider e as janelas das contas que podem servir.
struct CascadeLine: Hashable, Sendable {
    /// O lugar da linha, a contar do topo do painel.
    let index: Int
    /// Quantas linhas entram na cascata no painel inteiro.
    let count: Int

    /// Quanto a linha espera para começar.
    var delay: TimeInterval {
        Motion.PanelOpening.cascadeDelay(ofLine: index, among: count)
    }

    /// A linha que fica tantas linhas abaixo desta.
    func advanced(by lines: Int) -> CascadeLine {
        CascadeLine(index: index + lines, count: count)
    }

    /// Onde começa cada parte que se segue a esta linha, de cima para baixo,
    /// pelas linhas que cada uma tem.
    func starts(ofPartsWith sizes: [Int]) -> [CascadeLine] {
        var next = self
        return sizes.map { size in
            defer { next = next.advanced(by: size) }
            return next
        }
    }

    /// Onde começa cada pool do painel.
    static func starts(of pools: [ShownPool]) -> [CascadeLine] {
        let sizes = pools.map(\.cascadeLineCount)
        return CascadeLine(index: 0, count: sizes.reduce(0, +)).starts(ofPartsWith: sizes)
    }
}

extension ShownAccount {
    /// As linhas da conta na cascata: as suas janelas, quando pode servir. As
    /// últimas medições só se veem a pedido e não entram.
    var cascadeLineCount: Int {
        account.state.canServe ? windows.count : 0
    }
}

extension ShownProvider {
    /// A linha do total e as das contas.
    var cascadeLineCount: Int {
        1 + accounts.reduce(0) { $0 + $1.cascadeLineCount }
    }
}

extension ShownPool {
    var cascadeLineCount: Int {
        providers.reduce(0) { $0 + $1.cascadeLineCount }
    }
}
