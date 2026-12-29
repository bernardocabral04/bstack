import Foundation

@testable import CPAQuotasKit

// O que os testes dos estados do painel partilham: a hora dada e a região.
// `minute`, `hour` e `day` são os de `QueryTestSupport.swift`.

/// A hora dada: quarta-feira, 16 de dezembro de 2026, 17:58 UTC.
let panelNow = Date(timeIntervalSince1970: 1_797_443_880)
let panelRegion = RegionSettings(locale: Locale(identifier: "en_GB"), timeZone: TimeZone(identifier: "UTC")!)

/// As 17:42 e as 18:40 do dia da hora dada.
let at1742 = panelNow.addingTimeInterval(-16 * minute)
let at1840 = panelNow.addingTimeInterval(42 * minute)

/// Um pool tal como se mostra, sem contas.
func shownPool(_ pool: Pool = .work, _ status: PoolReadStatus, lastReadAt: Date? = nil) -> ShownPool {
    ShownPool(pool: pool, status: status, level: .normal, lastReadAt: lastReadAt, providers: [])
}
