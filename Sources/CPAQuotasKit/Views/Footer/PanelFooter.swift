import SwiftUI

/// O rodapé, fixo no fundo do painel: o fio, a hora da última atualização, o
/// símbolo de atualizar e o botão do menu de comandos. Por cima de «Updated …»,
/// de cima para baixo: «Notifications off», com os avisos da app desligados,
/// «Sample data», com dados fictícios, e a consulta falhada.
/// Depois de «Copy Summary», «Summary copied» ocupa o lugar de «Updated …».
struct PanelFooter<Commands: View>: View {
    /// A hora da última consulta bem-sucedida; `nil` enquanto não houver nenhuma.
    let updatedAt: Date?
    /// A consulta falhada a dizer por cima de «Updated …»; `nil` quando a última
    /// tentativa correu bem, e quando é o corpo do painel sem dados que a diz.
    let failedRefresh: PanelContent.FailedAttempt?
    /// Há uma consulta em curso.
    let isRefreshing: Bool
    let isSampleData: Bool
    /// Pede uma consulta. `nil` nos 10 s em que um pedido não lança outra, e
    /// quando não há a quem pedir: o símbolo de atualizar fica apagado.
    let onRefresh: (@MainActor () -> Void)?
    /// O que o botão «…» abre.
    @ViewBuilder let commands: Commands

    @Environment(\.locale) private var locale
    @Environment(\.timeZone) private var timeZone
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    /// O que quem monta a app diz dos avisos; sem ele, o rodapé não diz nada deles.
    @Environment(NotificationsStatus.self) private var notifications: NotificationsStatus?

    /// O menu de comandos avisa-a de que o resumo foi copiado.
    @State private var copyConfirmation = SummaryCopyConfirmation()

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            // O fio: o separador do sistema, na medida que o sistema lhe dá.
            Divider()
                .overlay(ColorRole.hairline.color)
            VStack(alignment: .leading, spacing: 0) {
                if let notifications, notifications.isOff {
                    NotificationsOffLine(status: notifications)
                }
                if isSampleData {
                    Text(FooterWording.sampleData)
                        .frame(height: Measure.rowHeight)
                }
                if let failedRefresh {
                    FailedRefreshLine(failedRefresh: failedRefresh)
                }
                HStack(spacing: Measure.Spacing.pt6) {
                    updated
                    Spacer(minLength: 0)
                    Button {
                        onRefresh?()
                    } label: {
                        RefreshSymbol(isRefreshing: isRefreshing)
                    }
                    .buttonStyle(.borderless)
                    // Apagado enquanto a consulta decorre e nos 10 s seguintes: o
                    // símbolo roda, mas um clique não lançava outra.
                    .disabled(!RefreshIndication.offersRefresh(isRefreshing: isRefreshing, canRequest: onRefresh != nil))
                    .help(Self.refreshNow)
                    .accessibilityLabel(Self.refreshNow)
                    Menu {
                        commands
                    } label: {
                        Symbol.commandMenu.spokenImage
                    }
                    .menuStyle(.borderlessButton)
                    .menuIndicator(.hidden)
                    .fixedSize()
                    // O menu de comandos avisa o rodapé de que copiou o resumo.
                    .environment(copyConfirmation)
                }
                .frame(height: Measure.rowHeight)
            }
            .font(TypeRole.detail.font)
            .foregroundStyle(ColorRole.secondaryText.color)
            .lineLimit(1)
            .padding(.horizontal, Measure.panelSideMargin)
            .padding(.vertical, Measure.Spacing.pt4)
        }
    }

    /// O que o botão de atualizar pede, para quem passa o cursor e para o VoiceOver.
    private static var refreshNow: String { "Refresh Now" }

    /// «Updated 17:58», com a hora pelas definições de região do Mac. Antes da
    /// primeira consulta bem-sucedida não há hora a dizer. Com «Reduzir
    /// movimento» ligado, «Updating…» fica no seu lugar enquanto a consulta decorre.
    /// Depois de «Copy Summary», é «Summary copied» que fica no seu lugar.
    @ViewBuilder private var updated: some View {
        if copyConfirmation.isShown {
            Text(SummaryCopyConfirmation.text)
        } else if RefreshIndication(isRefreshing: isRefreshing, reduceMotion: reduceMotion) == .updatingText {
            Text(RefreshIndication.updating)
        } else if let updatedAt {
            let region = RegionSettings(locale: locale, timeZone: timeZone)
            let clock = Text(CompactNumber.clock(updatedAt, in: region)).font(TypeRole.detail.valueFont)
            Text("Updated \(clock)")
        }
    }
}

/// Os textos do rodapé que o resumo também escreve, com as mesmas palavras.
enum FooterWording {
    /// O que o rodapé diz quando a app corre com dados fictícios.
    static let sampleData = "Sample data"
}
