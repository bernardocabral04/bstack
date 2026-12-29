import Foundation
import Testing

@testable import CPAQuotasKit

@Suite("O estado de uma medição")
struct ReadingStateTests {
    @Test("Uma medição recente, com a reposição por vir, é atual")
    func current() {
        #expect(window().readingState(at: queryNow) == .current)
    }

    @Test("Com a reposição já passada, a janela está reposta sem leitura")
    func resetPassed() {
        #expect(window(resetIn: -minute).readingState(at: queryNow) == .resetWithoutReading)
    }

    @Test("A reposição à hora dada já passou")
    func resetAtTheGivenTime() {
        #expect(window(resetIn: 0).readingState(at: queryNow) == .resetWithoutReading)
    }

    @Test("A reposição passada vale mais do que a idade da medição")
    func resetBeatsOld() {
        #expect(window(observedAgo: 3 * day, resetIn: -hour).readingState(at: queryNow) == .resetWithoutReading)
    }

    @Test("Com mais de 24 horas, a medição é antiga")
    func olderThanADay() {
        #expect(window(observedAgo: 24 * hour + 1).readingState(at: queryNow) == .old(clockMismatch: false))
    }

    @Test("Com 24 horas certas, a medição ainda é atual")
    func exactlyADay() {
        #expect(window(observedAgo: 24 * hour).readingState(at: queryNow) == .current)
    }

    @Test("Mais velha do que a duração da sua janela, a medição é antiga")
    func olderThanItsWindow() {
        let fiveHours = window("5h", duration: 5 * hour, observedAgo: 5 * hour + 1, resetIn: hour)
        #expect(fiveHours.readingState(at: queryNow) == .old(clockMismatch: false))
    }

    @Test("Com a idade igual à duração da janela, a medição ainda é atual")
    func exactlyItsWindow() {
        let fiveHours = window("5h", duration: 5 * hour, observedAgo: 5 * hour, resetIn: hour)
        #expect(fiveHours.readingState(at: queryNow) == .current)
    }

    @Test("Uma janela sem duração conhecida só envelhece pelas 24 horas")
    func unknownDuration() {
        let unknown = window("novel", kind: .unknown, duration: nil, observedAgo: 23 * hour)
        #expect(unknown.readingState(at: queryNow) == .current)
    }

    @Test("Mais de 2 minutos no futuro, a medição é antiga e marcada para «clock mismatch»")
    func fromTheFuture() {
        #expect(window(observedAgo: -(2 * minute + 1)).readingState(at: queryNow) == .old(clockMismatch: true))
    }

    @Test("Até 2 minutos no futuro, a medição é atual")
    func slightlyAhead() {
        #expect(window(observedAgo: -2 * minute).readingState(at: queryNow) == .current)
    }

    @Test("A mesma medição envelhece com a hora dada")
    func agesWithTheGivenTime() {
        let reading = window(observedAgo: hour, resetIn: 2 * day)
        #expect(reading.readingState(at: queryNow) == .current)
        #expect(reading.readingState(at: queryNow.addingTimeInterval(day)) == .old(clockMismatch: false))
        #expect(reading.readingState(at: queryNow.addingTimeInterval(2 * day)) == .resetWithoutReading)
    }
}

@Suite("Os limiares de uma janela")
struct WindowLevelTests {
    @Test(
        "Uma medição atual nos 20% ou menos é atenção, e nos 5% ou menos crítica",
        arguments: [
            (62.0, QuotaLevel.normal), (20.01, .normal), (20, .attention), (5.01, .attention), (5, .critical),
            (0, .critical),
        ])
    func thresholds(remaining: Double, level: QuotaLevel) {
        #expect(window(remaining: remaining).level(at: queryNow) == level)
    }

    @Test(
        "O limiar compara a percentagem arredondada a duas casas, como o relatório do CLI de gestão",
        arguments: [
            (20.004, QuotaLevel.attention), (20.006, .normal), (5.004, .critical), (5.006, .attention),
        ])
    func roundsToTwoPlaces(remaining: Double, level: QuotaLevel) {
        #expect(window(remaining: remaining).level(at: queryNow) == level)
    }

    @Test(
        "A meio de duas centésimas vale o arredondamento do Python: 20,005 são 20 e 5,005 são 5",
        arguments: [
            (20.005, QuotaLevel.attention), (5.005, .critical), (20.015, .normal), (5.015, .attention),
        ])
    func roundsHalfwayLikePython(remaining: Double, level: QuotaLevel) {
        #expect(window(remaining: remaining).level(at: queryNow) == level)
        #expect(QuotaLevel(remainingPercent: remaining) == level)
    }

    @Test("Uma medição antiga não marca a sua janela")
    func oldDoesNotMark() {
        #expect(window(remaining: 3, observedAgo: 2 * day).level(at: queryNow) == nil)
    }

    @Test("Uma janela reposta sem leitura não tem número nem nível")
    func resetHasNoNumber() {
        let reset = window(remaining: 3, resetIn: -minute)
        #expect(reset.level(at: queryNow) == nil)
        #expect(reset.remainingPercent(at: queryNow) == nil)
    }

    @Test("Uma medição antiga continua a ter o seu número")
    func oldKeepsItsNumber() {
        #expect(window(remaining: 41, observedAgo: 2 * day).remainingPercent(at: queryNow) == 41)
    }
}
