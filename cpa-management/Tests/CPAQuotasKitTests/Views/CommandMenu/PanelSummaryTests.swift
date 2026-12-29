import Foundation
import Testing

@testable import CPAQuotasKit

// `window`, `account` e `listing` são os de `QueryTestSupport.swift`; `panelNow`
// e `panelRegion`, os de `PanelStatesTestSupport.swift`.

/// A hora dada: quarta-feira, 16 de dezembro de 2026, 17:58 UTC.
private let now = panelNow

/// Sábado às 09:00 e terça às 08:15, a contar da hora dada.
private let untilSaturday0900 = 2 * day + 15 * hour + 2 * minute
private let untilTuesday0815 = 5 * day + 14 * hour + 17 * minute

/// O que a loja sabe depois de uma consulta bem-sucedida à hora dada.
private func state(
    _ pools: [Pool: PoolState], updatedAt: Date? = now, lastAttempt: RefreshAttempt? = nil,
    shared: [SharedAccount] = []
) -> RefreshState {
    RefreshState(
        pools: pools, lastRefreshAt: updatedAt,
        lastAttempt: lastAttempt ?? updatedAt.map { .succeeded(at: $0, incomplete: false) },
        sharedAccounts: shared)
}

/// Um pool lido à hora dada.
private func read(_ listing: PoolListing, status: PoolReadStatus = .read, at readAt: Date = now) -> PoolState {
    PoolState(status: status, lastReading: listing, lastReadAt: readAt)
}

private func summary(_ state: RefreshState, isSampleData: Bool = false) -> String {
    state.summary(at: now, in: panelRegion, isSampleData: isSampleData)
}

private func lines(_ state: RefreshState) -> [String] {
    summary(state).components(separatedBy: "\n")
}

@Suite("O texto do resumo")
struct PanelSummaryTests {
    @Test("segue o painel linha a linha: a hora, o pool com a versão, os totais, as contas e as janelas")
    func followsThePanelLineByLine() {
        let shared = account(
            "c…@example.com", pool: .personal, provider: .codex,
            windows: [window(remaining: 37, resetIn: untilTuesday0815, now: now)])
        let personal = listing(
            .personal,
            account(
                "a…@example.com", pool: .personal,
                windows: [
                    window(remaining: 44, resetIn: untilSaturday0900, now: now),
                    window("5h", duration: 5 * hour, remaining: 62, resetIn: hour + 42 * minute, now: now),
                ]),
            account(
                "b…@example.com", pool: .personal,
                windows: [window(remaining: 62, resetIn: untilSaturday0900, now: now)]),
            shared,
            account("r…@example.org", pool: .personal, provider: .codex, state: .tokenExpired))
        let state = state(
            [.personal: read(personal)],
            shared: [
                SharedAccount(
                    provider: .codex, credentialName: shared.credentialName,
                    pools: [.personal, .work, .studio])
            ])

        #expect(
            summary(state) == """
                CPA Quotas · Wed 16 Dec 17:58

                Personal · CLIProxyAPI 8.1.27
                  Claude · 106% of 200%
                    a…@example.com
                      5h              62%  resets 19:40
                      7d              44%  resets Sat 09:00
                    b…@example.com
                      7d              62%  resets Sat 09:00
                  Codex · 37% of 100%
                    c…@example.com · shared with Work, Studio
                      7d              37%  resets Tue 08:15
                    r…@example.org · Token expired
                """)
    }

    @Test("a linha de um pool de versão desconhecida fica só com o nome")
    func aPoolOfUnknownVersionKeepsOnlyItsName() {
        let work = listing(.work, version: nil, account(windows: [window(now: now)]))
        #expect(lines(state([.work: read(work)]))[2] == "Work")
    }

    @Test("um total sem medição escreve-se com as palavras do painel, «Claude · No reading»")
    func aTotalWithNoReadingUsesThePanelWords() {
        let work = listing(.work, account())
        #expect(
            Array(lines(state([.work: read(work)])).dropFirst(2)) == [
                "Work · CLIProxyAPI 8.1.27",
                "  Claude · No reading",
                "    a…@example.com · No reading",
            ])
    }

    @Test("um provider sem contas que possam servir diz-o por palavras, com o nível")
    func aProviderWithNoServingAccountSaysSo() {
        let work = listing(
            .work,
            account(state: .disabled, windows: [window(now: now)]),
            account("b…@example.com", state: .needsReauthentication))
        // As últimas medições de uma conta que não pode servir ficam fechadas, como no painel.
        #expect(
            Array(lines(state([.work: read(work)])).dropFirst(2)) == [
                "Work · CLIProxyAPI 8.1.27",
                "  Claude · No account can serve · critical",
                "    a…@example.com · Disabled",
                "    b…@example.com · Needs reauthentication",
            ])
    }

    @Test("os pools por ler dizem o estado na linha do pool, e o pool sem acesso o que o resolve")
    func unreadPoolsSayTheirState() {
        let at1742 = now.addingTimeInterval(-16 * minute)
        let personal = listing(.personal, unreadable: 1, account(pool: .personal, windows: [window(now: now)]))
        let work = listing(.work, account(windows: [window(observedAgo: 16 * minute, now: now)]))
        let state = state([
            .personal: read(personal, status: .partial),
            .work: read(work, status: .unreachable, at: at1742),
            .studio: PoolState(status: .noAccess(.noKey), lastReading: nil, lastReadAt: nil),
        ])
        #expect(
            summary(state) == """
                CPA Quotas · Wed 16 Dec 17:58

                Personal · CLIProxyAPI 8.1.27 · Incomplete · account not read
                  Claude · 62% of 100%
                    a…@example.com
                      7d              62%  resets Sat 17:58

                Work · CLIProxyAPI 8.1.27 · Work unreachable · last read 17:42
                  Claude · 62% of 100%
                    a…@example.com
                      7d              62%  resets Sat 17:58

                Studio · No access · no key
                  Store the management key for Studio with the keys script.
                """)
    }

    @Test("um pool que deixou de responder e nunca foi lido fica só com a sua linha")
    func anUnreachablePoolNeverReadKeepsOnlyItsLine() {
        let work = listing(.work, account(windows: [window(now: now)]))
        let state = state([
            .personal: PoolState(status: .unreachable, lastReading: nil, lastReadAt: nil),
            .work: read(work),
        ])
        #expect(Array(lines(state)[2...3]) == ["Personal · Personal unreachable", ""])
    }

    @Test("as medições antigas dizem a idade, e o total que as tem diz «old reading»")
    func oldReadingsSayTheirAge() {
        let work = listing(
            .work,
            account(windows: [
                window(remaining: 44, observedAgo: 3 * day, now: now),
                window("5h", duration: 5 * hour, remaining: 80, observedAgo: -10 * minute, resetIn: 2 * hour, now: now),
                window(
                    "1h", duration: hour, remaining: 9, observedAgo: 50 * minute, resetIn: -18 * minute, now: now),
            ]))
        #expect(
            Array(lines(state([.work: read(work)])).dropFirst(2)) == [
                "Work · CLIProxyAPI 8.1.27",
                "  Claude · 44% of 100% · old reading",
                "    a…@example.com",
                "      1h             Reset 17:40 · no new reading",
                "      5h              80%  clock mismatch",
                "      7d              44%  3d old",
            ])
    }

    @Test("os níveis vêm por palavras e sem símbolos, com as percentagens alinhadas à direita")
    func levelsComeInWords() {
        let work = listing(
            .work,
            account(windows: [
                window(remaining: 12, now: now),
                window("5h", duration: 5 * hour, remaining: 0.4, resetIn: 30 * minute, now: now),
                window(
                    "7d_sonnet", kind: .perModel, duration: 7 * day, remaining: 100, resetIn: untilSaturday0900,
                    now: now),
            ]))
        #expect(
            Array(lines(state([.work: read(work)])).dropFirst(2)) == [
                "Work · CLIProxyAPI 8.1.27",
                "  Claude · 12% of 100% · attention",
                "    a…@example.com",
                "      5h              <1%  resets in 30m · critical",
                "      7d              12%  resets Sat 17:58 · attention",
                "      7d · per model 100%  resets Sat 09:00",
            ])
    }

    @Test("um nome de janela desconhecido alarga a coluna do nome em todas as linhas")
    func anUnknownWindowNameWidensTheNameColumn() {
        let work = listing(
            .work,
            account(windows: [
                window(remaining: 62, now: now),
                window("a_window_of_tomorrow", kind: .unknown, duration: nil, remaining: 5, now: now),
            ]))
        #expect(
            Array(lines(state([.work: read(work)])).suffix(2)) == [
                "      7d                    62%  resets Sat 17:58",
                "      a_window_of_tomorrow   5%  resets Sat 17:58 · critical",
            ])
    }

    @Test("um nome de janela com caracteres compostos não se corta")
    func aWindowNameWithComposedCharactersIsNotCut() {
        let name = String(repeating: "🙂", count: 15)
        let work = listing(
            .work, account(windows: [window(name, kind: .unknown, duration: nil, remaining: 62, now: now)]))
        #expect(lines(state([.work: read(work)])).last == "      \(name)  62%  resets Sat 17:58")
    }

    @Test("uma pausa por modelo fica por baixo da conta, antes das janelas")
    func aModelPauseSitsUnderItsAccount() {
        let pause = ModelPause(model: "sonnet", until: now.addingTimeInterval(42 * minute), httpStatus: 429)
        let work = listing(.work, account(pauses: [pause], windows: [window(now: now)]))
        #expect(
            Array(lines(state([.work: read(work)])).suffix(3)) == [
                "    a…@example.com",
                "      Paused for sonnet until 18:40",
                "      7d              62%  resets Sat 17:58",
            ])
    }

    @Test("nunca tem um endereço completo: a conta só aparece mascarada")
    func neverCarriesAFullAddress() {
        let work = listing(
            .work,
            account("a…@example.com", name: "claude-alice@example.com", windows: [window(now: now)]),
            account("r…@example.org", provider: .codex, state: .tokenExpired, name: "codex-rui@example.org"))
        let text = summary(state([.work: read(work)]))
        #expect(text.contains("a…@example.com"))
        #expect(text.contains("r…@example.org"))
        #expect(!text.contains("alice"))
        #expect(!text.contains("rui"))
        #expect(!text.contains("id-"))
    }

    @Test("uma consulta falhada diz-se por baixo da hora da última atualização")
    func aFailedRefreshIsSaidUnderTheHeading() {
        let work = listing(.work, account(windows: [window(now: now)]))
        let at1742 = now.addingTimeInterval(-16 * minute)
        let state = state(
            [.work: read(work, at: at1742)], updatedAt: at1742, lastAttempt: .failed(.timedOut, at: now))
        #expect(
            Array(lines(state).prefix(4)) == [
                "CPA Quotas · Wed 16 Dec 17:42",
                "Refresh failed 17:58 · timed out",
                "",
                "Work · CLIProxyAPI 8.1.27",
            ])
    }

    @Test("sem dados diz «No data» e o motivo, e o pool sem acesso que a consulta falhada registou")
    func withNoDataItSaysSo() {
        #expect(summary(RefreshState()) == "CPA Quotas · No data")
        let state = state(
            [.work: PoolState(status: .noAccess(.keyRejected), lastReading: nil, lastReadAt: nil)],
            updatedAt: nil, lastAttempt: .failed(.noKeys, at: now))
        #expect(
            summary(state) == """
                CPA Quotas · No data
                Refresh failed 17:58 · no keys

                Work · No access · key rejected
                  Work rejected the stored key. Store the current one with the keys script.
                """)
    }

    @Test("com dados fictícios diz «Sample data», como o rodapé")
    func withSampleDataItSaysSo() {
        let work = listing(.work, account(windows: [window(now: now)]))
        let text = summary(state([.work: read(work)]), isSampleData: true)
        #expect(Array(text.components(separatedBy: "\n").prefix(3)) == ["CPA Quotas · Wed 16 Dec 17:58", "Sample data", ""])
    }

    @Test("é texto simples: nenhuma linha acaba em espaço e o texto não acaba em mudança de linha")
    func isPlainText() {
        let work = listing(
            .work, account(windows: [window(resetIn: -hour, now: now)]), account("b…@example.com"))
        let text = summary(state([.work: read(work)]))
        #expect(!text.hasSuffix("\n"))
        for line in text.components(separatedBy: "\n") {
            #expect(!line.hasSuffix(" "))
        }
    }
}
