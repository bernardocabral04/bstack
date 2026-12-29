import Foundation
import Testing

@testable import CPAQuotasKit

@Suite("A fixture das contas e das janelas")
struct SampleAccountsFixtureTests {
    /// O que uma conta mostra: o título, o estado ou «No reading», a marca, as
    /// notas e as janelas com a percentagem e o nível.
    private func lines(of account: ShownAccount, at now: Date, in region: RegionSettings) -> [String] {
        var title = AccountWording.title(of: account.account)
        if let state = AccountWording.stateLabel(of: account.account.state) {
            title += " | \(state.text)"
        } else if account.windows.isEmpty {
            title += " | \(AccountWording.noReading)"
        }
        if !account.sharedWith.isEmpty { title += " | \(AccountWording.sharedMark(with: account.sharedWith))" }
        let notes = account.account.modelPauses.map { AccountWording.pauseNote($0, at: now, in: region).text }
        let windows = account.windows.map { window in
            let percent = window.remainingPercent.map(CompactNumber.percent) ?? "-"
            let level = window.level.map { "\($0)" } ?? "no level"
            return "  \(window.label) \(percent) \(level)"
        }
        return [title] + notes.map { "  \($0)" } + windows
    }

    @Test(
        "mostra, a qualquer hora, cada estado de conta e de janela que o ticket pede",
        arguments: [
            Date(timeIntervalSince1970: 1_797_443_880),
            Date(timeIntervalSince1970: 1_797_443_880 + 200 * 86400 + 5 * 3600),
        ]
    )
    func showsEveryAccountAndWindowState(now: Date) async throws {
        let file = try #require(
            Bundle.module.url(forResource: "sample-accounts", withExtension: "json", subdirectory: "Fixtures"),
            "Falta a fixture sample-accounts.json"
        )
        let reader = ManagementReader(
            transport: FixtureTransport(file: file, now: { now }), keychain: FixtureKeychain(file: file))
        let refresh = await reader.refresh(at: now)

        var pools: [Pool: PoolState] = [:]
        for pool in Pool.allCases {
            let read = try #require(refresh.reads[pool])
            pools[pool] = PoolState(status: read.status, lastReading: read.listing, lastReadAt: now)
        }
        let state = RefreshState(
            pools: pools, lastRefreshAt: now, lastAttempt: .succeeded(at: now, incomplete: refresh.incomplete),
            sharedAccounts: SharedAccounts.among(pools.values.compactMap(\.lastReading)))
        let region = RegionSettings(locale: Locale(identifier: "en_GB"), timeZone: TimeZone(identifier: "UTC")!)

        var shown: [String] = []
        for pool in state.shownPools(at: now) {
            shown.append("\(pool.pool.name)")
            for provider in pool.providers {
                shown.append("\(provider.provider.name) \(provider.total.text)")
                for account in provider.accounts { shown += lines(of: account, at: now, in: region) }
            }
        }
        // A hora a que a pausa acaba depende da hora dada: confere-se à parte.
        let pause = "  Paused for claude-opus-5 until "
        #expect(shown.filter { $0.hasPrefix(pause) }.count == 1)

        #expect(
            shown.filter { !$0.hasPrefix(pause) } == [
                "Personal",
                "Claude 108% of 300%",
                "Claude · a…@example.com | shared with Work, Studio",
                "  5h 62% normal",
                "  7d 44% normal",
                "  7d · per model 75% normal",
                "Claude · be…@example.org",
                "  5h 0% critical",
                "  7d 60% normal",
                "Claude · br…@example.org",
                "  5h 18% attention",
                "  7d 4% critical",
                "Claude · c…@example.com | Token expired",
                "  5h 12% attention",
                "  7d 66% normal",
                "Claude · d…@example.com | Needs reauthentication",
                "Codex at least 74% of 300%",
                "Codex · e…@example.com | shared with Work",
                "  5h 70% normal",
                "  7d 45% normal",
                "  Monthly 88% normal",
                "Codex · f…@example.org | No reading",
                "Codex · l…@departamento-de-engenharia.test | shared with Work, Studio",
                "  7d 29% normal",
                "Work",
                "Claude 44% of 100%",
                "Claude · a…@example.com | shared with Personal, Studio",
                "  5h 62% normal",
                "  7d 44% normal",
                "  7d · per model 75% normal",
                "Claude · g…@example.org | Disabled",
                "  7d 70% no level",
                "Claude · h…@example.com | Unavailable",
                "Claude · i…@example.org | Error",
                "  5h 93% normal",
                "  7d 50% normal",
                "Claude · j…@example.com | Unknown state",
                "Codex 74% of 200%",
                "Codex · l…@departamento-de-engenharia.test | shared with Personal, Studio",
                "  7d 29% normal",
                "Codex · e…@example.com | shared with Personal",
                "  5h 70% normal",
                "  7d 45% normal",
                "  Monthly 88% normal",
                "Studio",
                "Claude 44% of 100%",
                "Claude · a…@example.com | shared with Personal, Work",
                "  5h 62% normal",
                "  7d 44% normal",
                "  7d · per model 75% normal",
                "Codex 120% of 200%",
                "Codex · m…@studio.test",
                "  7d 91% normal",
                "Codex · l…@departamento-de-engenharia.test | shared with Personal, Work",
                "  7d 29% normal",
            ])
    }
}
