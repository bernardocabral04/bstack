import SwiftUI

/// O que o painel pequeno diz sem nunca ter havido uma consulta bem-sucedida:
/// «No data» e, por baixo, o motivo, que é a consulta falhada por inteiro. Antes
/// de a primeira consulta acabar não há motivo a dizer.
struct NoDataMessage: View {
    /// A consulta falhada; `nil` enquanto a primeira consulta não acaba.
    let failedRefresh: PanelContent.FailedAttempt?

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(RefreshWording.noData)
                .font(TypeRole.detail.font)
                .foregroundStyle(ColorRole.primaryText.color)
                .frame(height: Measure.rowHeight)
            if let failedRefresh {
                FailedRefreshLine(failedRefresh: failedRefresh)
            }
        }
        .lineLimit(1)
        .padding(.horizontal, Measure.panelSideMargin)
        .padding(.vertical, Measure.Spacing.pt4)
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}
