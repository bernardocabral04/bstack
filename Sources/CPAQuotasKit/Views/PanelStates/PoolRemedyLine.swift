import SwiftUI

/// A linha por baixo da faixa de um pool sem acesso: o que resolve o problema,
/// em texto secundário. É uma frase completa e passa para a linha seguinte
/// quando não cabe na largura do painel.
struct PoolRemedyLine: View {
    let remedy: ValueLabel

    var body: some View {
        ValueText(label: remedy, role: .detail)
            .foregroundStyle(ColorRole.secondaryText.color)
            .multilineTextAlignment(.leading)
            .fixedSize(horizontal: false, vertical: true)
            .padding(.horizontal, Measure.panelSideMargin)
            .padding(.vertical, Measure.Spacing.pt4)
            .frame(maxWidth: .infinity, minHeight: Measure.rowHeight, alignment: .leading)
    }
}
