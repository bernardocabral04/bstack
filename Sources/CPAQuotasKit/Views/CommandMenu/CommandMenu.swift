import SwiftUI

/// O menu de comandos: o que o botão «…» do rodapé abre. Um menu do sistema só
/// com texto, sem símbolos: «Copy Summary», «Open Report» e, depois de um
/// separador, «Quit CPA Quotas». Só tem ações de consulta: nenhum comando altera
/// o CPA.
///
/// «Open Report» só aparece quando o comando de relatório do CLI de gestão está
/// instalado neste Mac; com dados fictícios e no ensaio aparece apagado, com a
/// razão por baixo (`ReportCommand`).
public struct CommandMenu: View {
    private let commands: QueryCommands

    @Environment(\.locale) private var locale
    @Environment(\.timeZone) private var timeZone
    /// A confirmação do rodapé; `nil` fora dele.
    @Environment(SummaryCopyConfirmation.self) private var copyConfirmation: SummaryCopyConfirmation?

    public init(commands: QueryCommands) {
        self.commands = commands
    }

    public var body: some View {
        Button("Copy Summary") {
            commands.copy(commands.summary(RegionSettings(locale: locale, timeZone: timeZone)))
            copyConfirmation?.confirm()
        }
        switch commands.report() {
        case .hidden:
            EmptyView()
        case .available:
            Button("Open Report") { commands.openReport() }
        case .unavailable(let reason):
            Button {
            } label: {
                Text("Open Report")
                // A segunda linha de um comando de menu: a razão por baixo, como
                // no menu da conta.
                Text(reason)
                    .font(TypeRole.menuReason.font)
                    .foregroundStyle(ColorRole.secondaryText.color)
            }
            .disabled(true)
        }
        Divider()
        Button("Quit CPA Quotas") { commands.quit() }
    }
}

/// O que os comandos do menu de comandos fazem. As vistas não sabem quem copia,
/// quem abre o relatório nem quem fecha a app: é o ponto de entrada que o diz.
public struct QueryCommands {
    /// O resumo tal como o painel se mostra agora, com as horas pela região dada.
    let summary: @MainActor (RegionSettings) -> String
    /// Põe um texto na área de transferência.
    let copy: @MainActor (String) -> Void
    /// Como «Open Report» se mostra agora.
    let report: @MainActor () -> ReportCommand
    /// Abre o relatório no terminal por omissão do Mac.
    let openReport: @MainActor () -> Void
    /// Fecha a app.
    let quit: @MainActor () -> Void

    public init(
        summary: @escaping @MainActor (RegionSettings) -> String,
        copy: @escaping @MainActor (String) -> Void,
        report: @escaping @MainActor () -> ReportCommand,
        openReport: @escaping @MainActor () -> Void,
        quit: @escaping @MainActor () -> Void
    ) {
        self.summary = summary
        self.copy = copy
        self.report = report
        self.openReport = openReport
        self.quit = quit
    }
}

// MARK: - Previews

extension QueryCommands {
    /// Comandos que não fazem nada, para os previews.
    fileprivate static func inert(report: ReportCommand) -> QueryCommands {
        QueryCommands(
            summary: { _ in "" }, copy: { _ in }, report: { report }, openReport: {}, quit: {})
    }
}

#Preview("Command menu") {
    Menu("Commands") {
        CommandMenu(commands: .inert(report: .available))
    }
    .padding()
}

#Preview("Command menu · no report command") {
    Menu("Commands") {
        CommandMenu(commands: .inert(report: .hidden))
    }
    .padding()
}

#Preview("Command menu · sample data") {
    Menu("Commands") {
        CommandMenu(commands: .inert(report: .unavailable(reason: AccountMenuOffer.sampleDataReason)))
    }
    .padding()
}
