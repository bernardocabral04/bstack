import Foundation
import Testing

@testable import CPAQuotasKit

@Suite("As janelas que uma conta mostra")
struct ShownWindowsTests {
    @Test("Duas janelas Codex com a mesma duração são uma só, com a medição mais recente")
    func codexSameDuration() {
        let codex = account(
            provider: .codex,
            windows: [
                window("primary", remaining: 80, observedAgo: 30 * minute),
                window("secondary", remaining: 71, observedAgo: 5 * minute),
            ])

        let shown = codex.shownWindows(at: queryNow)

        #expect(shown.map(\.label) == ["7d"])
        #expect(shown.map(\.remainingPercent) == [71])
    }

    @Test("Com a mesma hora nas duas, fica sempre a mesma, venham pela ordem que vierem")
    func codexTie() {
        let primary = window("primary", remaining: 80)
        let secondary = window("secondary", remaining: 71)

        let oneWay = account(provider: .codex, windows: [primary, secondary]).shownWindows(at: queryNow)
        let otherWay = account(provider: .codex, windows: [secondary, primary]).shownWindows(at: queryNow)

        #expect(oneWay.map(\.remainingPercent) == [80])
        #expect(otherWay.map(\.remainingPercent) == [80])
    }

    @Test("Duas janelas Codex de durações diferentes continuam a ser duas")
    func codexDifferentDurations() {
        let codex = account(
            provider: .codex,
            windows: [
                window("primary", duration: 5 * hour, remaining: 80, resetIn: hour),
                window("secondary", remaining: 71),
            ])

        #expect(codex.shownWindows(at: queryNow).map(\.label) == ["5h", "7d"])
    }

    @Test("Uma janela Codex de nome desconhecido não se junta a uma conhecida da mesma duração")
    func codexUnknownStaysApart() {
        let codex = account(
            provider: .codex,
            windows: [
                window("primary", remaining: 80),
                window("tertiary", kind: .unknown, remaining: 12),
            ])

        #expect(codex.shownWindows(at: queryNow).map(\.label) == ["7d", "tertiary"])
    }

    @Test("No Claude, a janela geral de 7 dias e a de 7 dias por modelo são duas")
    func claudeSameDurationStaysApart() {
        let claude = account(windows: [window("7d_oi", kind: .perModel, remaining: 40), window("7d", remaining: 62)])

        #expect(claude.shownWindows(at: queryNow).map(\.label) == ["7d", "7d · per model"])
    }

    @Test("Só se mostram as janelas com medição nos últimos 7 dias")
    func lastSevenDays() {
        let claude = account(windows: [
            window("5h", duration: 5 * hour, observedAgo: 7 * day + 1, resetIn: -6 * day),
            window("7d", observedAgo: 7 * day, resetIn: -hour),
        ])

        #expect(claude.shownWindows(at: queryNow).map(\.label) == ["7d"])
    }

    @Test("A medição guardada envelhece pela hora dada, e ao passar dos 7 dias a janela deixa de se mostrar")
    func agesOut() {
        let claude = account(windows: [window("7d", observedAgo: hour)])

        #expect(claude.shownWindows(at: queryNow.addingTimeInterval(6 * day)).count == 1)
        #expect(claude.shownWindows(at: queryNow.addingTimeInterval(7 * day)).isEmpty)
    }

    @Test("Sem nenhuma janela medida, a conta não mostra janelas: não há medição")
    func noReading() {
        #expect(account().shownWindows(at: queryNow).isEmpty)
    }

    @Test("As janelas vão da mais curta para a mais longa, com o nome desconhecido depois das conhecidas")
    func order() {
        let claude = account(windows: [
            window("zeta", kind: .unknown, duration: nil),
            window("7d_oi", kind: .perModel),
            window("alpha", kind: .unknown, duration: nil),
            window("7d"),
            window("5h", duration: 5 * hour, resetIn: hour),
        ])

        #expect(claude.shownWindows(at: queryNow).map(\.label) == ["5h", "7d", "7d · per model", "alpha", "zeta"])
    }

    @Test("Uma janela de nome desconhecido mostra-se com o nome tal como vem")
    func unknownNameAsIs() {
        let claude = account(windows: [window("7D_Sonnet", kind: .unknown, duration: nil)])

        #expect(claude.shownWindows(at: queryNow).map(\.label) == ["7D_Sonnet"])
    }

    @Test("Uma janela reposta sem leitura mostra-se sem número: nunca um 100% presumido")
    func resetWithoutReading() throws {
        let claude = account(windows: [window("7d", remaining: 9, observedAgo: 2 * hour, resetIn: -hour)])

        let shown = try #require(claude.shownWindows(at: queryNow).first)

        #expect(shown.state == .resetWithoutReading)
        #expect(shown.remainingPercent == nil)
        #expect(shown.level == nil)
    }

    @Test("Cada janela traz o estado, o número e o nível da sua medição")
    func carriesTheReading() throws {
        let claude = account(windows: [
            window("5h", duration: 5 * hour, remaining: 18, resetIn: hour),
            window("7d", remaining: 4, observedAgo: 2 * day),
        ])

        let shown = claude.shownWindows(at: queryNow)

        #expect(shown.map(\.state) == [.current, .old(clockMismatch: false)])
        #expect(shown.map(\.remainingPercent) == [18, 4])
        #expect(shown.map(\.level) == [.attention, nil])
    }
}
