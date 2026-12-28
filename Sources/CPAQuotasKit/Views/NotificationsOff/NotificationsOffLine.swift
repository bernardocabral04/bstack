import SwiftUI

/// Os avisos da app desligados, numa linha do rodapé: o sino cortado,
/// «Notifications off» e o botão «Open Settings». Fica por cima das outras
/// linhas do rodapé, por ser a que menos muda. Não é um interruptor: o botão só
/// abre as Definições do sistema.
struct NotificationsOffLine: View {
    let status: NotificationsStatus

    var body: some View {
        HStack(spacing: Measure.Spacing.pt4) {
            // A linha diz o estado por palavras: o símbolo cala-se.
            Symbol.notificationsOff.silentImage
            Text(NotificationsOffWording.off)
            Spacer(minLength: Measure.Spacing.pt6)
            // O botão do sistema, tal como vem, no tamanho que cabe na linha.
            Button(NotificationsOffWording.openSettings) { status.openSettings() }
                .controlSize(.small)
        }
        .frame(height: Measure.rowHeight)
    }
}

/// Os textos da linha dos avisos desligados, como o ADR 0012 os escreve.
enum NotificationsOffWording {
    static let off = "Notifications off"
    static let openSettings = "Open Settings"
}

#Preview("Footer · notifications off") {
    PanelFooter(
        updatedAt: Date(timeIntervalSince1970: 1_797_443_880), failedRefresh: nil, isRefreshing: false,
        isSampleData: false, onRefresh: {}
    ) {
        Button("Quit CPA Quotas") {}
    }
    .environment(NotificationsStatus(isOff: true, openSettings: {}))
    .frame(width: Measure.panelWidth)
}

#Preview("Footer · notifications off, sample data and failed refresh") {
    PanelFooter(
        updatedAt: Date(timeIntervalSince1970: 1_797_443_880),
        failedRefresh: PanelContent.FailedAttempt(failure: .timedOut, at: Date(timeIntervalSince1970: 1_797_444_000)),
        isRefreshing: false, isSampleData: true, onRefresh: {}
    ) {
        Button("Quit CPA Quotas") {}
    }
    .environment(NotificationsStatus(isOff: true, openSettings: {}))
    .frame(width: Measure.panelWidth)
}
