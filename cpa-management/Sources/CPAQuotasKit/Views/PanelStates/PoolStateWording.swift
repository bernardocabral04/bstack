import Foundation

/// O estado do pool inteiro, tal como a faixa o escreve à direita: o símbolo de
/// nível e o texto.
struct PoolStateLabel: Hashable, Sendable {
    let symbol: Symbol
    let label: ValueLabel
}

/// Os textos de um pool por ler, escritos como a tabela «Pools por ler e consulta
/// falhada» do ADR 0012 os escreve. Não decide como o pool foi lido: escreve o
/// que as regras dizem dele.
enum PoolStateWording {
    /// O que a faixa diz do pool inteiro. `nil` num pool lido, que não diz nada:
    /// o pool de versão desconhecida também foi lido por inteiro.
    static func bandState(of pool: ShownPool, at now: Date, in region: RegionSettings) -> PoolStateLabel? {
        guard let symbol = bandSymbol(of: pool.status), let label = bandLabel(of: pool, at: now, in: region)
        else { return nil }
        return PoolStateLabel(symbol: symbol, label: label)
    }

    /// O texto do estado do pool inteiro. `nil` num pool lido.
    private static func bandLabel(of pool: ShownPool, at now: Date, in region: RegionSettings) -> ValueLabel? {
        switch pool.status {
        case .read:
            return nil
        case .partial:
            return ValueLabel(parts: [.words("Incomplete · account not read")])
        case .unreachable:
            // Um pool nunca lido desde o arranque não tem última leitura a dizer.
            guard let lastReadAt = pool.lastReadAt else {
                return ValueLabel(parts: [.words("\(pool.pool.name) unreachable")])
            }
            return ValueLabel(parts: [
                .words("\(pool.pool.name) unreachable · last read "),
                .value(CompactNumber.dayAndClock(lastReadAt, at: now, in: region)),
            ])
        case .noAccess(let reason):
            return noAccess(reason, at: now, in: region)
        }
    }

    /// O símbolo de nível com que a faixa escreve o estado do pool inteiro: o
    /// triângulo num pool que respondeu em parte ou sem acesso, o octógono num que
    /// deixou de responder. `nil` num pool lido, que não diz nada.
    static func bandSymbol(of status: PoolReadStatus) -> Symbol? {
        switch status {
        case .read: nil
        case .partial, .noAccess: .attentionLevel
        case .unreachable: .criticalLevel
        }
    }

    /// A linha por baixo da faixa de um pool sem acesso: o que resolve o problema.
    /// `nil` nos outros pools.
    static func remedy(of pool: ShownPool, at now: Date, in region: RegionSettings) -> ValueLabel? {
        guard case .noAccess(let reason) = pool.status else { return nil }
        let name = pool.pool.name
        switch reason {
        case .noKey:
            return ValueLabel(parts: [.words("Store the management key for \(name) with the keys script.")])
        case .keyRejected:
            return ValueLabel(parts: [
                .words("\(name) rejected the stored key. Store the current one with the keys script.")
            ])
        case .blocked(let until):
            return ValueLabel(parts: [
                .words("\(name) blocked this Mac after failed keys. The app asks again at "),
                .value(CompactNumber.dayAndClock(until, at: now, in: region)),
                .words("."),
            ])
        case .managementAPIOff:
            return ValueLabel(parts: [.words("Turn on the management API in \(name).")])
        case .oldVersion:
            return ValueLabel(parts: [.words("Update \(name) to CLIProxyAPI \(CPAVersion.minimumReadable) or later.")])
        case .unexpectedResponse:
            return ValueLabel(parts: [.words("\(name) answered in a form this version does not know.")])
        }
    }

    /// «No access», com a razão depois de « · », em minúscula.
    private static func noAccess(_ reason: NoAccessReason, at now: Date, in region: RegionSettings) -> ValueLabel {
        let opening = "No access · "
        switch reason {
        case .noKey:
            return ValueLabel(parts: [.words(opening + "no key")])
        case .keyRejected:
            return ValueLabel(parts: [.words(opening + "key rejected")])
        case .blocked(let until):
            return ValueLabel(parts: [
                .words(opening + "blocked until "), .value(CompactNumber.dayAndClock(until, at: now, in: region)),
            ])
        case .managementAPIOff:
            return ValueLabel(parts: [.words(opening + "management API off")])
        case .oldVersion:
            return ValueLabel(parts: [.words(opening + "needs CLIProxyAPI \(CPAVersion.minimumReadable)")])
        case .unexpectedResponse:
            return ValueLabel(parts: [.words(opening + "unexpected response")])
        }
    }
}

/// Os textos da consulta falhada e do painel sem dados.
enum RefreshWording {
    /// O que o painel diz sem nunca ter havido uma consulta bem-sucedida.
    static let noData = "No data"

    /// A consulta falhada: «Refresh failed 17:58 · timed out», com a hora a que
    /// falhou e o motivo depois de « · », em minúscula.
    static func failed(_ failed: PanelContent.FailedAttempt, in region: RegionSettings) -> ValueLabel {
        let reason =
            switch failed.failure {
            case .noConnection: "no connection"
            case .timedOut: "timed out"
            case .unexpectedFormat: "unexpected format"
            case .noKeys: "no keys"
            }
        return ValueLabel(parts: [
            .words("Refresh failed "), .value(CompactNumber.clock(failed.at, in: region)), .words(" · \(reason)"),
        ])
    }
}
