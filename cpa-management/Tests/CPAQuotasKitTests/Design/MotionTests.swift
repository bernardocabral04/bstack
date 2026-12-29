import Foundation
import Testing

@testable import CPAQuotasKit

@Suite("Design: os tempos do movimento")
struct MotionTests {
    private func delay(_ line: Int, among count: Int) -> Double {
        (Motion.PanelOpening.cascadeDelay(ofLine: line, among: count) * 1000).rounded() / 1000
    }

    @Test("Os tempos são os da tabela «Movimento»")
    func timesAreTheOnesOfTheTable() {
        #expect(Motion.PanelOpening.barFill == 0.450)
        #expect(Motion.PanelOpening.cascadeStep == 0.045)
        #expect(Motion.PanelOpening.cascadeLimit == 0.600)
        #expect(Motion.PanelOpening.numberCount == 0.450)
        #expect(Motion.NewRefresh.barBounce == 0.550)
        #expect(Motion.NewRefresh.numberCount == 0.450)
        #expect(Motion.NewRefresh.highlight == 0.900)
    }

    @Test("Na cascata cada linha começa 45 ms depois da anterior")
    func eachLineStartsOneStepAfterThePrevious() {
        #expect(delay(0, among: 3) == 0)
        #expect(delay(1, among: 3) == 0.045)
        #expect(delay(2, among: 3) == 0.090)
        #expect(delay(13, among: 14) == 0.585)
    }

    @Test("A cascata inteira não passa de 600 ms: com mais linhas, o passo encolhe")
    func theWholeCascadeStaysWithinItsLimit() {
        #expect(delay(14, among: 15) == 0.600)
        #expect(delay(7, among: 15) == 0.300)
        #expect(delay(30, among: 31) == 0.600)
        #expect(delay(15, among: 31) == 0.300)
        #expect(delay(1, among: 61) == 0.010)
    }

    @Test("Uma linha sozinha, ou fora da conta, não espera nem passa do limite")
    func aLoneLineDoesNotWait() {
        #expect(delay(0, among: 1) == 0)
        #expect(delay(0, among: 0) == 0)
        #expect(delay(5, among: 3) == 0.225)
        #expect(delay(40, among: 3) == 0.600)
    }
}
