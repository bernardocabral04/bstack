import SwiftUI

extension View {
    /// As margens de uma linha que fica por baixo de uma conta: a margem do
    /// painel dos dois lados e, à esquerda, o recuo das janelas.
    func indentedUnderAccount() -> some View {
        padding(.leading, Measure.panelSideMargin + Measure.windowIndent)
            .padding(.trailing, Measure.panelSideMargin)
    }
}
