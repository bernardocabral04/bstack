import Foundation
import Testing

@testable import CPAQuotasKit

@Suite("O que a faixa diz do pool inteiro")
struct PoolStateWordingTests {
    private func band(_ pool: ShownPool) -> PoolStateLabel? {
        PoolStateWording.bandState(of: pool, at: panelNow, in: panelRegion)
    }

    private func remedy(_ pool: ShownPool) -> String? {
        PoolStateWording.remedy(of: pool, at: panelNow, in: panelRegion)?.text
    }

    @Test("um pool lido não diz nada na faixa nem por baixo dela")
    func aReadPoolSaysNothing() {
        #expect(band(shownPool(.work, .read, lastReadAt: panelNow)) == nil)
        #expect(remedy(shownPool(.work, .read, lastReadAt: panelNow)) == nil)
    }

    @Test("um pool de versão desconhecida não diz nada na faixa, e o seu nível não muda")
    func aPoolOfUnknownVersionSaysNothing() throws {
        // `window`, `account` e `listing` são os de `QueryTestSupport.swift`.
        func shown(version: CPAVersion?) throws -> ShownPool {
            let reading = listing(.work, version: version, account(windows: [window(now: panelNow)]))
            let state = RefreshState(
                pools: [.work: PoolState(status: .read, lastReading: reading, lastReadAt: panelNow)],
                lastRefreshAt: panelNow, lastAttempt: .succeeded(at: panelNow, incomplete: true))
            return try #require(PanelContent(state: state, at: panelNow).pools.first)
        }
        let unknown = try shown(version: nil)
        #expect(band(unknown) == nil)
        #expect(remedy(unknown) == nil)
        #expect(unknown.level == .normal)
        #expect(unknown.level == (try shown(version: CPAVersion(major: 8, minor: 1, patch: 27))).level)
    }

    @Test("um pool que respondeu em parte diz «Incomplete · account not read», com o triângulo")
    func aPartialPoolSaysIncomplete() {
        let state = band(shownPool(.work, .partial, lastReadAt: panelNow))
        #expect(state?.label.text == "Incomplete · account not read")
        #expect(state?.symbol == .attentionLevel)
        #expect(remedy(shownPool(.work, .partial, lastReadAt: panelNow)) == nil)
    }

    @Test("um pool que deixou de responder diz o nome e a hora da última leitura, com o octógono")
    func anUnreachablePoolSaysItsLastRead() {
        let state = band(shownPool(.work, .unreachable, lastReadAt: at1742))
        #expect(state?.label.text == "Work unreachable · last read 17:42")
        #expect(state?.label.parts == [.words("Work unreachable · last read "), .value("17:42")])
        #expect(state?.symbol == .criticalLevel)
        #expect(remedy(shownPool(.work, .unreachable, lastReadAt: at1742)) == nil)
    }

    @Test("a última leitura de outro dia leva o dia da semana")
    func aLastReadOnAnotherDayCarriesTheWeekday() {
        // 15 de dezembro de 2026 é uma terça-feira.
        let state = band(shownPool(.personal, .unreachable, lastReadAt: at1742.addingTimeInterval(-day)))
        #expect(state?.label.text == "Personal unreachable · last read Tue 17:42")
    }

    @Test("um pool que deixou de responder e nunca foi lido diz só «… unreachable»")
    func anUnreachablePoolNeverReadSaysOnlyUnreachable() {
        #expect(band(shownPool(.work, .unreachable))?.label.text == "Work unreachable")
        #expect(band(shownPool(.studio, .unreachable))?.label.text == "Studio unreachable")
        #expect(band(shownPool(.work, .unreachable))?.symbol == .criticalLevel)
    }

    @Test("um pool sem acesso diz a razão na faixa, com o triângulo, e por baixo o que a resolve")
    func eachNoAccessReasonHasItsBandAndItsRemedy() {
        let table: [(NoAccessReason, String, String)] = [
            (.noKey, "No access · no key", "Store the management key for Work with the keys script."),
            (
                .keyRejected, "No access · key rejected",
                "Work rejected the stored key. Store the current one with the keys script."
            ),
            (
                .blocked(until: at1840), "No access · blocked until 18:40",
                "Work blocked this Mac after failed keys. The app asks again at 18:40."
            ),
            (.managementAPIOff, "No access · management API off", "Turn on the management API in Work."),
            (
                .oldVersion, "No access · needs CLIProxyAPI 8.0.48",
                "Update Work to CLIProxyAPI 8.0.48 or later."
            ),
            (
                .unexpectedResponse, "No access · unexpected response",
                "Work answered in a form this version does not know."
            ),
        ]
        for (reason, bandText, remedyText) in table {
            let pool = shownPool(.work, .noAccess(reason))
            #expect(band(pool)?.label.text == bandText, "\(reason)")
            #expect(band(pool)?.symbol == .attentionLevel, "\(reason)")
            #expect(remedy(pool) == remedyText, "\(reason)")
        }
    }

    @Test("a frase que resolve nomeia o pool de que fala")
    func theRemedyNamesItsPool() {
        #expect(
            remedy(shownPool(.studio, .noAccess(.noKey)))
                == "Store the management key for Studio with the keys script.")
        #expect(remedy(shownPool(.personal, .noAccess(.managementAPIOff))) == "Turn on the management API in Personal.")
    }

    @Test("a hora do bloqueio vai como valor, na faixa e na frase")
    func theBlockTimeIsAValue() {
        let pool = shownPool(.work, .noAccess(.blocked(until: at1840)))
        #expect(band(pool)?.label.parts == [.words("No access · blocked until "), .value("18:40")])
        #expect(
            PoolStateWording.remedy(of: pool, at: panelNow, in: panelRegion)?.parts == [
                .words("Work blocked this Mac after failed keys. The app asks again at "), .value("18:40"),
                .words("."),
            ])
    }
}

@Suite("O que o painel diz de uma consulta falhada e de não ter dados")
struct RefreshWordingTests {
    @Test("a consulta falhada diz a hora e o motivo")
    func theFailedRefreshSaysWhenAndWhy() {
        let table: [(RefreshFailure, String)] = [
            (.noConnection, "Refresh failed 17:58 · no connection"),
            (.timedOut, "Refresh failed 17:58 · timed out"),
            (.unexpectedFormat, "Refresh failed 17:58 · unexpected format"),
            (.noKeys, "Refresh failed 17:58 · no keys"),
        ]
        for (failure, text) in table {
            let label = RefreshWording.failed(PanelContent.FailedAttempt(failure: failure, at: panelNow), in: panelRegion)
            #expect(label.text == text, "\(failure)")
        }
    }

    @Test("a hora da consulta falhada vai como valor")
    func theFailureTimeIsAValue() {
        let label = RefreshWording.failed(PanelContent.FailedAttempt(failure: .timedOut, at: panelNow), in: panelRegion)
        #expect(label.parts == [.words("Refresh failed "), .value("17:58"), .words(" · timed out")])
    }

    @Test("sem dados diz «No data»")
    func noDataIsCapitalised() {
        #expect(RefreshWording.noData == "No data")
    }
}
