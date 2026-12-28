import Foundation

/// Um separador do topo do painel: o nome do pool e, quando o pool precisa de
/// atenção, o símbolo de nível que a faixa desse pool mostra, para um problema
/// num pool escondido não passar despercebido (ADR 0006, ask 42).
///
/// Não decide nenhum nível: lê o que as regras dão do pool e o estado que a faixa
/// escreve à direita.
struct PoolTab: Hashable, Sendable {
    let pool: Pool
    /// O símbolo à direita do nome; `nil` num pool sem nada a assinalar.
    let mark: Symbol?

    /// O nome do pool, tal como a interface o escreve.
    var name: String { pool.name }

    /// O que o VoiceOver lê do símbolo, depois do nome do pool: «attention»,
    /// «critical» ou «old reading». `nil` sem símbolo.
    var spokenMark: String? { mark?.spokenText }

    /// O que o VoiceOver lê do separador: o nome do pool e, quando o tem, o nome
    /// do símbolo, como lê uma linha («Work, critical»).
    var spokenLabel: String {
        [name, spokenMark].compactMap(\.self).joined(separator: ", ")
    }

    /// Include configured pools even while the first read is pending.
    static func tabs(of pools: [ShownPool]) -> [PoolTab] {
        let shown = Dictionary(pools.map { ($0.pool, $0) }, uniquingKeysWith: { first, _ in first })
        return Pool.allCases.map { pool in
            PoolTab(pool: pool, mark: shown[pool].flatMap(mark(of:)))
        }
    }

    /// O símbolo da faixa do pool, o mais grave dos dois que ela mostra: o do
    /// estado que escreve à direita e o do nível da sua coluna. Sem dados atuais a
    /// coluna apaga-se, e o separador leva o relógio, se o estado não disser mais.
    private static func mark(of pool: ShownPool) -> Symbol? {
        let state = PoolStateWording.bandSymbol(of: pool.status)
        let level: Symbol? =
            switch pool.level {
            case .normal: nil
            case .attention: .attentionLevel
            case .critical: .criticalLevel
            case .noCurrentData: .oldReading
            }
        if state == .criticalLevel || level == .criticalLevel { return .criticalLevel }
        if state == .attentionLevel || level == .attentionLevel { return .attentionLevel }
        return level
    }
}
