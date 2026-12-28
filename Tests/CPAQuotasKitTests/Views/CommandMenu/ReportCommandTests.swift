import Testing

import CPAQuotasKit

@Suite("«Open Report» com dados fictícios e no ensaio")
struct ReportCommandTests {
    @Test("com os pools reais e o comando instalado, abre o relatório")
    func availableWithTheRealPools() {
        #expect(ReportCommand(commandInstalled: true, isSampleData: false) == .available)
    }

    @Test("sem o comando instalado não aparece, com dados verdadeiros ou fictícios")
    func hiddenWithoutTheCommand() {
        #expect(ReportCommand(commandInstalled: false, isSampleData: false) == .hidden)
        #expect(ReportCommand(commandInstalled: false, isSampleData: true) == .hidden)
    }

    @Test("com dados fictícios ou no ensaio fica apagado, com a razão: o relatório lia os pools reais")
    func unavailableWithSampleData() {
        let command = ReportCommand(commandInstalled: true, isSampleData: true)
        #expect(command == .unavailable(reason: "Unavailable with sample data"))
        #expect(!command.canOpen)
    }

    @Test("só o comando disponível abre o relatório")
    func onlyTheAvailableCommandOpens() {
        #expect(ReportCommand.available.canOpen)
        #expect(!ReportCommand.hidden.canOpen)
    }
}
