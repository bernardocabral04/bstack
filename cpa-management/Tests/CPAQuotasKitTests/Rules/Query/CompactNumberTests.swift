import Foundation
import Testing

@testable import CPAQuotasKit

/// As definições de região do Mac do utilizador: 24 horas e o dia antes do mês.
private let british = RegionSettings(
    locale: Locale(identifier: "en_GB"), timeZone: TimeZone(identifier: "UTC")!)
private let american = RegionSettings(
    locale: Locale(identifier: "en_US"), timeZone: TimeZone(identifier: "UTC")!)

/// Uma hora escrita como ISO 8601, para os valores esperados.
private func at(_ text: String) -> Date {
    try! Date(text, strategy: .iso8601)
}

/// Segundos e o texto esperado. Escritos em segundos para o valor esperado não
/// sair de uma conta igual à da regra.
private let durations: [(TimeInterval, String)] = [
    (18_000, "5h"), (604_800, "7d"), (86_400, "1d"), (129_600, "36h"), (5_400, "90m"),
]
private let timesLeft: [(TimeInterval, String)] = [
    (2_520, "in 42m"), (8_100, "in 2h 15m"), (273_600, "in 3d 4h"), (2_579, "in 42m"), (7_200, "in 2h"),
    (260_400, "in 3d"), (30, "in <1m"),
]
private let ages: [(TimeInterval, String)] = [
    (10_200, "2h old"), (342_000, "3d old"), (2_520, "42m old"), (20, "<1m old"),
]

@Suite("Os números em estilo compacto")
struct CompactNumberTests {
    @Test(
        "A percentagem é inteira, sem espaço antes de «%»",
        arguments: [
            (62.0, "62%"), (61.5, "62%"), (61.4, "61%"), (100, "100%"), (0, "0%"), (106, "106%"), (1, "1%"),
        ])
    func percent(remaining: Double, text: String) {
        #expect(CompactNumber.percent(remaining) == text)
    }

    @Test("Abaixo de 1% e acima de zero escreve-se «<1%»", arguments: [0.01, 0.4, 0.5, 0.99])
    func belowOnePercent(remaining: Double) {
        #expect(CompactNumber.percent(remaining) == "<1%")
    }

    @Test(
        "A duração de uma janela escreve-se colada à unidade",
        arguments: durations)
    func duration(seconds: TimeInterval, text: String) {
        #expect(CompactNumber.duration(seconds) == text)
    }

    @Test(
        "O tempo que falta leva as duas unidades maiores",
        arguments: timesLeft)
    func timeLeft(seconds: TimeInterval, text: String) {
        #expect(CompactNumber.timeLeft(until: queryNow.addingTimeInterval(seconds), at: queryNow) == text)
    }

    @Test(
        "A idade de uma medição leva só a unidade maior",
        arguments: ages)
    func age(seconds: TimeInterval, text: String) {
        #expect(CompactNumber.age(of: queryNow.addingTimeInterval(-seconds), at: queryNow) == text)
    }

    @Test("A hora segue o relógio de 24 horas da região")
    func clock() {
        #expect(CompactNumber.clock(at("2026-12-16T18:40:00Z"), in: british) == "18:40")
        #expect(CompactNumber.clock(at("2026-12-16T09:00:00Z"), in: british) == "09:00")
    }

    @Test("Numa região de 12 horas, a hora leva a parte do dia")
    func twelveHourClock() {
        let text = CompactNumber.clock(at("2026-12-16T18:40:00Z"), in: american)
        #expect(text.hasPrefix("6:40"))
        #expect(text.hasSuffix("PM"))
    }

    @Test("A hora escreve-se no fuso que a função recebe")
    func timeZone() {
        let tokyo = RegionSettings(locale: Locale(identifier: "en_GB"), timeZone: TimeZone(identifier: "Asia/Tokyo")!)
        #expect(CompactNumber.clock(at("2026-12-16T18:40:00Z"), in: tokyo) == "03:40")
    }

    @Test("No mesmo dia, o dia e a hora são só a hora")
    func sameDay() {
        #expect(CompactNumber.dayAndClock(at("2026-12-16T18:40:00Z"), at: queryNow, in: british) == "18:40")
    }

    @Test("De um a sete dias de calendário, leva o dia da semana")
    func otherDayWithinSevenDays() {
        #expect(CompactNumber.dayAndClock(at("2026-12-17T00:00:00Z"), at: queryNow, in: british) == "Thu 00:00")
        #expect(CompactNumber.dayAndClock(at("2026-12-18T09:00:00Z"), at: queryNow, in: british) == "Fri 09:00")
        #expect(CompactNumber.dayAndClock(at("2026-12-22T09:00:00Z"), at: queryNow, in: british) == "Tue 09:00")
    }

    @Test("A sete dias, o dia da semana é o de hoje e quer dizer o da semana seguinte")
    func sevenDaysAway() {
        // A hora dada é uma quarta-feira; a reposição de hoje seria só a hora.
        #expect(CompactNumber.dayAndClock(at("2026-12-23T09:00:00Z"), at: queryNow, in: british) == "Wed 09:00")
        #expect(CompactNumber.dayAndClock(at("2026-12-23T23:59:00Z"), at: queryNow, in: british) == "Wed 23:59")
    }

    @Test("A oito dias ou mais, leva o dia e o mês, pela ordem da região")
    func furtherAway() {
        #expect(CompactNumber.dayAndClock(at("2026-12-24T00:00:00Z"), at: queryNow, in: british) == "24 Dec 00:00")
        #expect(CompactNumber.dayAndClock(at("2026-12-24T09:00:00Z"), at: queryNow, in: british) == "24 Dec 09:00")
        #expect(CompactNumber.dayAndClock(at("2026-12-24T09:00:00Z"), at: queryNow, in: american).hasPrefix("Dec 24 9:00"))
    }

    @Test("Numa região de 12 horas, o dia da semana vem antes da hora com a parte do dia")
    func weekdayInTwelveHourRegion() {
        let text = CompactNumber.dayAndClock(at("2026-12-23T09:00:00Z"), at: queryNow, in: american)
        #expect(text.hasPrefix("Wed 9:00"))
        #expect(text.hasSuffix("AM"))
    }

    @Test("Uma hora passada escreve-se da mesma forma, com a mesma fronteira")
    func past() {
        #expect(CompactNumber.dayAndClock(at("2026-12-15T23:30:00Z"), at: queryNow, in: british) == "Tue 23:30")
        #expect(CompactNumber.dayAndClock(at("2026-12-09T00:00:00Z"), at: queryNow, in: british) == "Wed 00:00")
        #expect(CompactNumber.dayAndClock(at("2026-12-08T23:30:00Z"), at: queryNow, in: british) == "8 Dec 23:30")
        #expect(CompactNumber.dayAndClock(at("2026-12-01T23:30:00Z"), at: queryNow, in: british) == "1 Dec 23:30")
    }

    @Test("O dia é o do fuso que a função recebe")
    func dayFollowsTheTimeZone() {
        // 16 de dezembro às 23:30 UTC já é dia 17 em Tóquio, e a hora dada também lá é dia 16.
        let tokyo = RegionSettings(locale: Locale(identifier: "en_GB"), timeZone: TimeZone(identifier: "Asia/Tokyo")!)
        #expect(CompactNumber.dayAndClock(at("2026-12-16T23:30:00Z"), at: queryNow, in: tokyo) == "Thu 08:30")
    }
}
