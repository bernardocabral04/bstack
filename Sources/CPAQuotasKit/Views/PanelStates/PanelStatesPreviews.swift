import SwiftUI

// Os previews dos estados do painel inteiro, um por estado, com dados
// fictícios: nenhum vem de um pool. Cada um parte do que a loja de estado
// guardaria e passa pelas regras, como o painel na app.

private enum PreviewData {
    /// Quarta-feira, 16 de dezembro de 2026, 17:58 UTC.
    static let now = Date(timeIntervalSince1970: 1_797_443_880)

    static let minute: TimeInterval = 60
    static let hour: TimeInterval = 3600
    static let day: TimeInterval = 86400

    static func window(
        _ name: String, duration: TimeInterval, remaining: Double, observedAgo: TimeInterval = 5 * minute,
        resetIn: TimeInterval
    ) -> QuotaWindow {
        QuotaWindow(
            name: name, kind: .general, duration: duration, reset: now.addingTimeInterval(resetIn),
            reading: Reading(remainingPercent: remaining, observedAt: now.addingTimeInterval(-observedAgo)))
    }

    static func fiveHours(_ remaining: Double, observedAgo: TimeInterval = 5 * minute, resetIn: TimeInterval = 2 * hour)
        -> QuotaWindow
    {
        window("5h", duration: 5 * hour, remaining: remaining, observedAgo: observedAgo, resetIn: resetIn)
    }

    static func sevenDays(_ remaining: Double, observedAgo: TimeInterval = 5 * minute, resetIn: TimeInterval = 2 * day)
        -> QuotaWindow
    {
        window("7d", duration: 7 * day, remaining: remaining, observedAgo: observedAgo, resetIn: resetIn)
    }

    static func account(
        _ address: String, in pool: Pool, provider: Provider = .claude, state: AccountState = .active,
        priority: Int = 0, windows: [QuotaWindow] = []
    ) -> Account {
        let name = "\(provider.name.lowercased())-\(address)"
        return Account(
            pool: pool, provider: provider, id: CredentialID(name), credentialName: CredentialName(name),
            identityHash: AccountHash(hex: "\(pool.name)-\(name)"), maskedAddress: address, state: state,
            priority: priority, modelPauses: [], windows: windows)
    }

    /// Um pool lido há `readAgo`, com as contas dadas.
    static func read(
        _ pool: Pool, _ accounts: [Account], status: PoolReadStatus = .read, unreadable: Int = 0,
        readAgo: TimeInterval = 0
    ) -> (Pool, PoolState) {
        let listing = PoolListing(
            pool: pool, version: CPAVersion(major: 8, minor: 1, patch: 27), accounts: accounts,
            unreadableAccountCount: unreadable)
        return (pool, PoolState(status: status, lastReading: listing, lastReadAt: now.addingTimeInterval(-readAgo)))
    }

    /// Um pool de que não há contas a mostrar.
    static func unread(_ pool: Pool, _ status: PoolReadStatus) -> (Pool, PoolState) {
        (pool, PoolState(status: status, lastReading: nil, lastReadAt: nil))
    }

    /// Um pool sem nada a assinalar, com contas só suas.
    static func fine(_ pool: Pool, readAgo: TimeInterval = 0) -> (Pool, PoolState) {
        let (claude, codex) =
            switch pool {
            case .personal: ("a…@example.com", "c…@example.org")
            case .work: ("d…@example.org", "e…@example.com")
            default: ("g…@studio.test", "h…@example.com")
            }
        return read(
            pool,
            [
                account(claude, in: pool, priority: 1, windows: [fiveHours(79), sevenDays(62)]),
                account(codex, in: pool, provider: .codex, windows: [sevenDays(37)]),
            ], readAgo: readAgo)
    }

    /// O que a loja sabe depois de uma consulta bem-sucedida há `refreshedAgo`.
    static func state(_ pools: [(Pool, PoolState)], refreshedAgo: TimeInterval = 0) -> RefreshState {
        let at = now.addingTimeInterval(-refreshedAgo)
        return RefreshState(
            pools: Dictionary(uniqueKeysWithValues: pools), lastRefreshAt: at,
            lastAttempt: .succeeded(at: at, incomplete: false))
    }

    /// O que a loja sabe sem nunca ter havido uma consulta bem-sucedida.
    static func neverRefreshed(_ pools: [(Pool, PoolState)] = [], failure: RefreshFailure?) -> RefreshState {
        RefreshState(
            pools: Dictionary(uniqueKeysWithValues: pools), lastAttempt: failure.map { .failed($0, at: now) })
    }

    // MARK: Os estados

    /// Medições antigas, uma do futuro e janelas repostas sem leitura.
    static let oldReadings = state([
        read(
            .personal,
            [
                account("a…@example.com", in: .personal, priority: 2, windows: [sevenDays(4, observedAgo: 26 * hour)]),
                account(
                    "b…@example.org", in: .personal, priority: 1,
                    windows: [fiveHours(60, observedAgo: 3 * hour, resetIn: -40 * minute), sevenDays(18)]),
                account(
                    "c…@example.com", in: .personal, provider: .codex, windows: [sevenDays(70, observedAgo: 3 * day)]),
            ]),
        read(
            .work,
            [
                account("d…@example.org", in: .work, windows: [sevenDays(50, observedAgo: -10 * minute)]),
                account("e…@example.com", in: .work, provider: .codex, windows: [sevenDays(80)]),
            ]),
        read(
            .studio,
            [
                account(
                    "g…@studio.test", in: .studio,
                    windows: [sevenDays(88, observedAgo: 2 * hour, resetIn: -hour)]),
                account(
                    "h…@example.com", in: .studio, provider: .codex, priority: 1,
                    windows: [sevenDays(91, observedAgo: 2 * hour, resetIn: -hour)]),
                account("i…@example.org", in: .studio, provider: .codex, windows: [sevenDays(40)]),
            ]),
    ])

    /// Um pool com uma conta de estado desconhecido e outro com uma conta ilegível.
    static let partial = state([
        fine(.personal),
        read(
            .work,
            [
                account("d…@example.org", in: .work, priority: 1, windows: [sevenDays(71)]),
                account("r…@example.com", in: .work, state: .unknown),
            ], status: .partial),
        read(
            .studio, [account("g…@studio.test", in: .studio, windows: [sevenDays(88)])],
            status: .partial, unreadable: 1),
    ])

    /// Um pool que deixou de responder com a última leitura, e outro nunca lido.
    static let unreachable = state([
        fine(.personal),
        read(
            .work,
            [
                account(
                    "d…@example.org", in: .work,
                    windows: [fiveHours(60, observedAgo: 36 * minute), sevenDays(71, observedAgo: 36 * minute)]),
                account(
                    "e…@example.com", in: .work, provider: .codex, windows: [sevenDays(80, observedAgo: 26 * minute)]),
            ], status: .unreachable, readAgo: 16 * minute),
        unread(.studio, .unreachable),
    ])

    /// Um pool sem acesso entre pools lidos.
    static let noAccess = state([
        fine(.personal),
        unread(.work, .noAccess(.keyRejected)),
        fine(.studio),
    ])

    /// As seis razões de um pool sem acesso, três de cada vez, sem nunca ter
    /// havido uma consulta bem-sucedida.
    static let noAccessKeys = neverRefreshed(
        [
            unread(.personal, .noAccess(.noKey)),
            unread(.work, .noAccess(.keyRejected)),
            unread(.studio, .noAccess(.blocked(until: now.addingTimeInterval(42 * minute)))),
        ], failure: .noKeys)

    static let noAccessAnswers = neverRefreshed(
        [
            unread(.personal, .noAccess(.managementAPIOff)),
            unread(.work, .noAccess(.oldVersion)),
            unread(.studio, .noAccess(.unexpectedResponse)),
        ], failure: .unexpectedFormat)

    /// Os três pools sem nada a assinalar, lidos há `ago`, e a consulta seguinte
    /// a falhar agora.
    private static func failed(_ failure: RefreshFailure, lastRefreshAgo ago: TimeInterval) -> RefreshState {
        var refreshed = state(Pool.allCases.map { fine($0, readAgo: ago) }, refreshedAgo: ago)
        refreshed.lastAttempt = .failed(failure, at: now)
        return refreshed
    }

    /// A última consulta bem-sucedida foi há dois minutos, e a seguinte falhou.
    static func failedRefresh(_ failure: RefreshFailure) -> RefreshState {
        failed(failure, lastRefreshAgo: 2 * minute)
    }

    /// A última consulta bem-sucedida tem mais de 10 minutos.
    static let noCurrentData = failed(.timedOut, lastRefreshAgo: 14 * minute)
}

/// O painel num estado, aberto no separador dado: o do pool onde o estado se vê.
/// Os outros separadores mudam-se no preview.
private struct PanelStatePreview: View {
    let state: RefreshState
    @State var chosen: Pool

    init(state: RefreshState, chosen: Pool = .personal) {
        self.state = state
        _chosen = State(initialValue: chosen)
    }

    var body: some View {
        QuotaPanel(
            state: state, chosenPool: $chosen, requestsHeldUntil: nil, isRefreshing: false, now: PreviewData.now,
            isSampleData: false, roomBelowTop: nil, onRefresh: {}
        ) {
            Button("Quit CPA Quotas") {}
        }
    }
}

#Preview("Old readings · old, clock mismatch, reset without reading") {
    PanelStatePreview(state: PreviewData.oldReadings)
}

#Preview("Pool partial · unknown state and account not read") {
    PanelStatePreview(state: PreviewData.partial, chosen: .work)
}

#Preview("Pool unreachable · with its last reading, and never read") {
    PanelStatePreview(state: PreviewData.unreachable, chosen: .work)
}

#Preview("Pool noAccess · among pools that were read") {
    PanelStatePreview(state: PreviewData.noAccess, chosen: .work)
}

#Preview("Pool noAccess · no key, key rejected, blocked · no data") {
    PanelStatePreview(state: PreviewData.noAccessKeys)
}

#Preview("Pool noAccess · API off, old version, unexpected response · no data") {
    PanelStatePreview(state: PreviewData.noAccessAnswers)
}

#Preview("No data · before the first refresh ends") {
    PanelStatePreview(state: PreviewData.neverRefreshed(failure: nil))
}

#Preview("Pool noAccess · in another tab, Personal read") {
    PanelStatePreview(state: PreviewData.noAccess)
}

#Preview("No data · the first refresh failed") {
    PanelStatePreview(state: PreviewData.neverRefreshed(failure: .noConnection))
}

#Preview("Failed refresh · no connection") {
    PanelStatePreview(state: PreviewData.failedRefresh(.noConnection))
}

#Preview("Failed refresh · timed out") {
    PanelStatePreview(state: PreviewData.failedRefresh(.timedOut))
}

#Preview("Failed refresh · unexpected format") {
    PanelStatePreview(state: PreviewData.failedRefresh(.unexpectedFormat))
}

#Preview("Failed refresh · no keys") {
    PanelStatePreview(state: PreviewData.failedRefresh(.noKeys))
}

#Preview("No current data · columns unlit, rows stay") {
    PanelStatePreview(state: PreviewData.noCurrentData)
}
