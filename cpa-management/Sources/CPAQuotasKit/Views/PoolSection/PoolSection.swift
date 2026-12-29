import SwiftUI

/// Um pool no painel: a sua faixa e, por provider, o total do pool e as contas
/// com as suas janelas, Claude e depois Codex, pela ordem que as regras dão. As
/// linhas ficam sempre no mesmo sítio: numa atualização só mudam os valores.
///
/// Um pool por ler di-lo na faixa. Um pool sem acesso não tem contas e leva por
/// baixo da faixa o que resolve o problema; um que deixou de responder fica com
/// as contas da última leitura, ou só com a faixa se nunca foi lido.
struct PoolSection: View {
    let pool: ShownPool
    /// A hora a que o painel se mostra.
    let now: Date
    /// O lugar da primeira linha do pool na cascata de abertura.
    let cascade: CascadeLine

    /// A altura do pool inteiro: a faixa fica presa no topo enquanto ele passa.
    @State private var height: CGFloat = 0

    @Environment(\.locale) private var locale
    @Environment(\.timeZone) private var timeZone

    var body: some View {
        let region = RegionSettings(locale: locale, timeZone: timeZone)
        VStack(spacing: 0) {
            PoolBand(
                pool: pool.pool, level: pool.level,
                state: PoolStateWording.bandState(of: pool, at: now, in: region)
            )
            // O que a faixa mostra da consulta: como o pool foi lido e o seu nível.
            .highlightsChange(of: BandShownByRefresh(status: pool.status, level: pool.level))
            .pinnedAtTop(ofPoolWithHeight: height)
            if let remedy = PoolStateWording.remedy(of: pool, at: now, in: region) {
                PoolRemedyLine(remedy: remedy)
            }
            let starts = cascade.starts(ofPartsWith: pool.providers.map(\.cascadeLineCount))
            ForEach(Array(zip(pool.providers, starts)), id: \.0.provider) { provider, start in
                ProviderTotalRow(provider: provider.provider, total: provider.total, cascade: start)
                // As janelas das contas vêm a seguir à linha do total.
                ForEach(Self.rows(of: provider.accounts, after: start.advanced(by: 1)), id: \.id) { row in
                    AccountSection(account: row.account, now: now, cascade: row.cascade)
                }
            }
        }
        // A faixa lê-se antes das linhas do seu pool, mesmo presa por cima delas.
        .accessibilityElement(children: .contain)
        .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { height = $0 }
    }

    private struct BandShownByRefresh: Equatable {
        let status: PoolReadStatus
        let level: PoolLevel
    }

    /// As contas com o que identifica a linha de cada uma: o hash da conta e,
    /// quando o pool traz o mesmo `name` mais de uma vez, a vez em que aparece.
    /// Assim as últimas medições abertas ficam com a sua conta quando outra sai.
    /// Cada conta sabe também onde começam as suas janelas na cascata de abertura.
    private static func rows(
        of accounts: [ShownAccount], after first: CascadeLine
    ) -> [(id: String, account: ShownAccount, cascade: CascadeLine)] {
        var seen: [AccountHash: Int] = [:]
        let starts = first.starts(ofPartsWith: accounts.map(\.cascadeLineCount))
        return zip(accounts, starts).map { account, start in
            let hash = account.account.identityHash
            let occurrence = seen[hash, default: 0]
            seen[hash] = occurrence + 1
            return ("\(hash.hex)#\(occurrence)", account, start)
        }
    }
}
