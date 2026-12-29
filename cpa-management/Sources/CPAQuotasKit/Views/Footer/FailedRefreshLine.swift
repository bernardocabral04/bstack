import SwiftUI

/// A consulta falhada, numa linha com o triângulo: «Refresh failed 17:58 · timed
/// out». No rodapé fica por cima de «Updated …»; sem dados, é o motivo que o
/// painel pequeno diz por baixo de «No data».
struct FailedRefreshLine: View {
    let failedRefresh: PanelContent.FailedAttempt

    @Environment(\.locale) private var locale
    @Environment(\.timeZone) private var timeZone

    var body: some View {
        HStack(spacing: Measure.Spacing.pt4) {
            Symbol.attentionLevel.image
                .foregroundStyle(Symbol.attentionLevel.colorRole.color)
                .accessibilityHidden(true)
            ValueText(
                label: RefreshWording.failed(failedRefresh, in: RegionSettings(locale: locale, timeZone: timeZone)),
                role: .detail)
        }
        .foregroundStyle(ColorRole.secondaryText.color)
        .lineLimit(1)
        .frame(height: Measure.rowHeight)
        .accessibilityElement(children: .combine)
    }
}
