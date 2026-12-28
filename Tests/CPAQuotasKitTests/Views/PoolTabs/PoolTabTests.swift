import Foundation
import Testing

@testable import CPAQuotasKit

/// Um pool tal como se mostra, sem contas, com o estado e o nível dados.
private func pool(_ pool: Pool, _ status: PoolReadStatus = .read, level: PoolLevel) -> ShownPool {
    ShownPool(pool: pool, status: status, level: level, lastReadAt: nil, providers: [])
}

@Suite("Os separadores dos pools")
struct PoolTabTests {
    @Test("The sample tabs follow catalog order before readings arrive")
    func sampleTabsFollowCatalogOrder() {
        #expect(PoolTab.tabs(of: []).map(\.pool) == [.personal, .work, .studio])
        #expect(PoolTab.tabs(of: []).map(\.name) == ["Personal", "Work", "Studio"])
        let shown = [pool(.studio, level: .normal), pool(.personal, level: .normal)]
        #expect(PoolTab.tabs(of: shown).map(\.pool) == [.personal, .work, .studio])
    }

    @Test("um pool sem nada a assinalar não leva símbolo")
    func aPoolWithNothingToSignalHasNoMark() {
        let tabs = PoolTab.tabs(of: [pool(.personal, level: .normal)])
        #expect(tabs[0].mark == nil)
    }

    @Test("um pool que nenhuma leitura mostrou ainda não leva símbolo: o painel diz «No data»")
    func aPoolNotShownHasNoMark() {
        #expect(PoolTab.tabs(of: []).map(\.mark) == [nil, nil, nil])
    }

    @Test("um pool em atenção leva o triângulo, e um crítico o octógono, como a coluna da sua faixa")
    func theLevelOfTheBandGivesTheMark() {
        let tabs = PoolTab.tabs(of: [
            pool(.personal, level: .attention), pool(.work, level: .critical), pool(.studio, level: .normal),
        ])
        #expect(tabs.map(\.mark) == [.attentionLevel, .criticalLevel, nil])
    }

    @Test("sem dados atuais, a faixa apaga a coluna e o separador leva o relógio")
    func withoutCurrentDataTheTabTakesTheClock() {
        let tabs = PoolTab.tabs(of: [pool(.work, level: .noCurrentData)])
        #expect(tabs[1].mark == .oldReading)
    }

    @Test("o estado que a faixa escreve à direita dá o símbolo, mesmo sem dados atuais")
    func theStateOfTheBandGivesTheMarkWithoutCurrentData() {
        let tabs = PoolTab.tabs(of: [
            pool(.personal, .noAccess(.noKey), level: .noCurrentData),
            pool(.work, .unreachable, level: .noCurrentData),
            pool(.studio, .partial, level: .noCurrentData),
        ])
        #expect(tabs.map(\.mark) == [.attentionLevel, .criticalLevel, .attentionLevel])
    }

    @Test("entre o estado da faixa e o nível do pool, fica o mais grave")
    func theGravestOfStateAndLevelWins() {
        let tabs = PoolTab.tabs(of: [
            // Respondeu em parte, e uma janela das que leu está nos 5%.
            pool(.personal, .partial, level: .critical),
            // Deixou de responder: o octógono da faixa, por cima do nível.
            pool(.work, .unreachable, level: .attention),
        ])
        #expect(tabs[0].mark == .criticalLevel)
        #expect(tabs[1].mark == .criticalLevel)
    }

    @Test("o primeiro separador à esquerda é o último segmento do controlo, e a conta volta atrás")
    func theLeftmostTabIsTheLastSegment() {
        #expect((0..<3).map { PoolSegmentsView.segment(at: $0, among: 3) } == [2, 1, 0])
        for position in 0..<3 {
            let segment = PoolSegmentsView.segment(at: position, among: 3)
            #expect(PoolSegmentsView.segment(at: segment, among: 3) == position)
        }
    }

    @Test("o VoiceOver lê o nome do pool e, quando o tem, o nome do símbolo")
    func voiceOverReadsThePoolNameAndTheMark() {
        let tabs = PoolTab.tabs(of: [
            pool(.personal, level: .normal), pool(.work, level: .critical), pool(.studio, level: .noCurrentData),
        ])
        #expect(tabs.map(\.spokenMark) == [nil, "critical", "old reading"])
        #expect(tabs.map(\.spokenLabel) == ["Personal", "Work, critical", "Studio, old reading"])
        #expect(PoolTab.tabs(of: [pool(.work, level: .attention)])[1].spokenLabel == "Work, attention")
    }
}
