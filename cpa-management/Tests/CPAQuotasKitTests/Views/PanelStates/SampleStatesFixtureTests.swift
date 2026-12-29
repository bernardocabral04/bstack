import Foundation
import Testing

@testable import CPAQuotasKit

// As fixtures de `Fixtures/sample-states/`, lidas como a app as lê com
// `--fixture`: pelo transporte dos dados fictícios, o leitor, a loja e as regras.
// Cada teste confere o que o painel escreve, linha a linha.

/// A app com dados fictícios, sem interface: a loja sobre um ficheiro que o teste
/// pode trocar, como o utilizador troca o conteúdo do ficheiro com a app a correr.
@MainActor
private final class SampleApp {
    let clock: FakeClock
    let store: StateStore
    private let file: URL

    init(_ fixture: String, at now: Date = panelNow) throws {
        file = FileManager.default.temporaryDirectory.appendingPathComponent("sample-states-\(UUID().uuidString).json")
        clock = FakeClock(now: now)
        let transport = FixtureTransport(file: file, now: { [clock] in clock.now })
        store = StateStore(
            reader: ManagementReader(transport: transport, keychain: FixtureKeychain(file: file)), clock: clock)
        try swap(to: fixture)
    }

    deinit { try? FileManager.default.removeItem(at: file) }

    /// Troca o conteúdo do ficheiro pelo de outra fixture.
    func swap(to fixture: String) throws {
        let (name, folder) =
            fixture.hasPrefix("../")
            ? (String(fixture.dropFirst(3)), "Fixtures") : (fixture, "Fixtures/sample-states")
        let source = try #require(
            Bundle.module.url(forResource: name, withExtension: "json", subdirectory: folder),
            "Falta a fixture \(fixture).json")
        try Data(contentsOf: source).write(to: file)
    }

    func refresh() async {
        await store.refreshForAction()
    }

    var content: PanelContent { PanelContent(state: store.state, at: clock.now) }

    /// O que o painel escreve à hora do relógio.
    var lines: [String] { panelLines(of: content, at: clock.now) }

    /// As linhas de um só pool.
    func lines(of pool: Pool) -> [String] {
        content.pools.filter { $0.pool == pool }.flatMap { poolLines(of: $0, at: clock.now) }
    }
}

private func symbolAndText(_ symbol: Symbol, _ text: String) -> String { "\(symbol) \(text)" }

/// As linhas de um pool: a faixa com o nível e o estado, a frase que resolve, e
/// por provider o total, as contas e as janelas.
private func poolLines(of pool: ShownPool, at now: Date) -> [String] {
    var lines: [String] = []
    var band = "[\(pool.level)] \(pool.pool.name)"
    if let state = PoolStateWording.bandState(of: pool, at: now, in: panelRegion) {
        band += " | " + symbolAndText(state.symbol, state.label.text)
    }
    lines.append(band)
    if let remedy = PoolStateWording.remedy(of: pool, at: now, in: panelRegion) { lines.append("  > \(remedy.text)") }
    for provider in pool.providers {
        lines.append("\(provider.provider.name) \(provider.total.text)")
        for account in provider.accounts {
            var title = AccountWording.title(of: account.account)
            if let state = AccountWording.stateLabel(of: account.account.state) {
                title += " | \(state.text)"
            } else if account.windows.isEmpty {
                title += " | \(AccountWording.noReading)"
            }
            if !account.sharedWith.isEmpty { title += " | \(AccountWording.sharedMark(with: account.sharedWith))" }
            lines.append(title)
            guard account.account.state.canServe else { continue }
            for window in account.windows {
                switch WindowLook(window, kind: .reading) {
                case .level(let level, let percent):
                    let reset = WindowWording.reset(window.window.reset, at: now, in: panelRegion).shown.text
                    lines.append("  \(window.label) \(CompactNumber.percent(percent)) \(level) · \(reset)")
                case .notCurrent(let percent, let mark, let note):
                    let noteText =
                        switch note {
                        case .age: WindowWording.age(of: window.window.reading, at: now).text
                        case .clockMismatch: WindowWording.clockMismatch
                        }
                    let markText = mark.map { " \($0)" } ?? ""
                    lines.append("  \(window.label) \(CompactNumber.percent(percent)) grey\(markText) · \(noteText)")
                case .resetWithoutReading:
                    let text = WindowWording.resetWithoutReading(window.window.reset, at: now, in: panelRegion).text
                    lines.append("  \(window.label) \(text)")
                }
            }
        }
    }
    return lines
}

/// O painel inteiro: «No data» e o motivo quando não há dados, os pools, e as
/// linhas do rodapé, de cima para baixo.
private func panelLines(of content: PanelContent, at now: Date) -> [String] {
    var lines: [String] = []
    func failed(_ attempt: PanelContent.FailedAttempt) -> String {
        symbolAndText(.attentionLevel, RefreshWording.failed(attempt, in: panelRegion).text)
    }
    if content.hasNoData { lines.append(RefreshWording.noData) }
    if let failure = content.failureUnderNoData { lines.append(failed(failure)) }
    lines += content.pools.flatMap { poolLines(of: $0, at: now) }
    if let failure = content.failureInFooter { lines.append(failed(failure)) }
    if let updatedAt = content.updatedAt {
        lines.append("Updated \(CompactNumber.clock(updatedAt, in: panelRegion))")
    }
    return lines
}

@MainActor
@Suite("As fixtures dos estados do painel")
struct SampleStatesFixtureTests {
    @Test("old-readings: medições antigas, uma do futuro e janelas repostas sem leitura")
    func oldReadings() async throws {
        let app = try SampleApp("old-readings")
        await app.refresh()

        #expect(
            app.lines == [
                "[normal] Personal",
                "Claude 22% of 200%",
                "Claude · a…@example.com",
                "  7d 4% grey oldReading · 1d old",
                "Claude · b…@example.org",
                "  5h Reset 17:18 · no new reading",
                "  7d 18% attention · resets Fri 17:58",
                "Codex 70% of 100%",
                "Codex · c…@example.com",
                "  7d 70% grey oldReading · 3d old",
                "[normal] Work",
                "Claude 50% of 100%",
                "Claude · d…@example.org",
                "  7d 50% grey oldReading · clock mismatch",
                "Codex 80% of 100%",
                "Codex · e…@example.com",
                "  7d 80% normal · resets Sun 17:58",
                "[normal] Studio",
                "Claude No reading",
                "Claude · g…@studio.test",
                "  7d Reset 16:58 · no new reading",
                "Codex at least 40% of 200%",
                "Codex · h…@example.com",
                "  7d Reset 16:58 · no new reading",
                "Codex · i…@example.org",
                "  7d 40% normal · resets Sun 17:58",
                "Updated 17:58",
            ])
    }

    @Test("partial: uma conta de estado desconhecido num pool e uma conta ilegível noutro")
    func partial() async throws {
        let app = try SampleApp("partial")
        await app.refresh()

        #expect(app.lines(of: .personal).first == "[normal] Personal")
        #expect(
            app.lines(of: .work) == [
                "[attention] Work | attentionLevel Incomplete · account not read",
                "Claude 71% of 100%",
                "Claude · d…@example.org",
                "  7d 71% normal · resets Sat 17:58",
                "Claude · r…@example.com | Unknown state",
            ])
        // A conta ilegível não tem linha e não entra na soma nem no máximo.
        #expect(
            app.lines(of: .studio) == [
                "[attention] Studio | attentionLevel Incomplete · account not read",
                "Claude 88% of 100%",
                "Claude · g…@studio.test",
                "  7d 88% normal · resets Sat 17:58",
                "Codex 40% of 100%",
                "Codex · i…@example.org",
                "  7d 40% normal · resets Sun 17:58",
            ])
    }

    @Test("unreachable, ao arrancar: o pool nunca lido mostra só a faixa")
    func unreachableNeverRead() async throws {
        let app = try SampleApp("unreachable")
        await app.refresh()

        #expect(app.lines(of: .work) == ["[critical] Work | criticalLevel Work unreachable"])
        #expect(app.lines(of: .personal).first == "[normal] Personal")
        #expect(app.lines(of: .personal).count > 1)
        #expect(app.lines.last == "Updated 17:58")
    }

    @Test("unreachable, depois de sample-normal: ficam as contas da última leitura, a envelhecer")
    func unreachableAfterARead() async throws {
        let app = try SampleApp("../sample-normal", at: at1742)
        await app.refresh()
        try app.swap(to: "unreachable")
        app.clock.advance(by: 16 * minute)
        await app.refresh()

        #expect(
            app.lines(of: .work) == [
                "[critical] Work | criticalLevel Work unreachable · last read 17:42",
                "Claude 133% of 200%",
                // A conta partilhada leva a medição mais recente, que veio de Personal.
                "Claude · a…@example.com | shared with Personal",
                "  5h 79% normal · resets 19:58",
                "  7d 62% normal · resets Sat 17:58",
                "Claude · d…@example.org",
                "  5h 60% normal · resets 19:42",
                "  7d 71% normal · resets Sat 17:42",
                "Codex 135% of 200%",
                "Codex · e…@example.com",
                "  7d 80% normal · resets Sun 17:42",
                "Codex · f…@example.org",
                "  7d 55% normal · resets Sun 17:42",
            ])
        #expect(app.lines.last == "Updated 17:58")

        // Um dia depois, sem mais leituras desse pool: as medições envelhecem.
        app.clock.advance(by: 25 * hour)
        let aged = app.lines(of: .work)
        #expect(aged.first == "[noCurrentData] Work | criticalLevel Work unreachable · last read Wed 17:42")
        #expect(aged.contains("  5h Reset Wed 19:42 · no new reading"))
        #expect(aged.contains("  7d 71% grey oldReading · 1d old"))
    }

    @Test("no-access: um pool rejeitou a chave e outro bloqueou o Mac, com outro lido")
    func noAccess() async throws {
        let app = try SampleApp("no-access")
        await app.refresh()

        #expect(app.lines(of: .personal).first == "[normal] Personal")
        #expect(
            app.lines(of: .work) == [
                "[attention] Work | attentionLevel No access · key rejected",
                "  > Work rejected the stored key. Store the current one with the keys script.",
            ])
        #expect(
            app.lines(of: .studio) == [
                "[attention] Studio | attentionLevel No access · blocked until 18:28",
                "  > Studio blocked this Mac after failed keys. The app asks again at 18:28.",
            ])
        #expect(app.lines.last == "Updated 17:58")
    }

    @Test("no-access-everywhere: sem dados, com o motivo, e só as faixas dos pools sem acesso")
    func noAccessEverywhere() async throws {
        let app = try SampleApp("no-access-everywhere")
        await app.refresh()

        #expect(
            app.lines == [
                "No data",
                "attentionLevel Refresh failed 17:58 · unexpected format",
                "[noCurrentData] Personal | attentionLevel No access · management API off",
                "  > Turn on the management API in Personal.",
                "[noCurrentData] Work | attentionLevel No access · needs CLIProxyAPI 8.0.48",
                "  > Update Work to CLIProxyAPI 8.0.48 or later.",
                "[noCurrentData] Studio | attentionLevel No access · unexpected response",
                "  > Studio answered in a form this version does not know.",
            ])
    }

    @Test("nothing-answers, ao arrancar: sem dados, com o motivo, e nenhum pool")
    func nothingAnswersAtLaunch() async throws {
        let app = try SampleApp("nothing-answers")
        #expect(app.lines == ["No data"])

        await app.refresh()
        #expect(app.lines == ["No data", "attentionLevel Refresh failed 17:58 · no connection"])
    }

    @Test("nothing-answers, depois de sample-normal: fica a última consulta, e o rodapé diz a falha")
    func nothingAnswersAfterARead() async throws {
        let app = try SampleApp("../sample-normal", at: panelNow.addingTimeInterval(-2 * minute))
        await app.refresh()
        let before = app.store.state
        try app.swap(to: "nothing-answers")
        app.clock.advance(by: 2 * minute)
        await app.refresh()

        #expect(app.content.pools == PanelContent(state: before, at: panelNow).pools)
        #expect(app.content.pools.map(\.pool) == [.personal, .work, .studio])
        #expect(app.lines.first == "[normal] Personal")
        #expect(
            app.lines.suffix(2) == ["attentionLevel Refresh failed 17:58 · no connection", "Updated 17:56"])

        // A consulta seguinte corre bem: a falha sai do rodapé.
        try app.swap(to: "../sample-normal")
        app.clock.advance(by: 2 * minute)
        await app.refresh()
        #expect(app.lines.last == "Updated 18:00")
        #expect(!app.lines.contains { $0.contains("Refresh failed") })
    }
}
