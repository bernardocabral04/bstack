import SwiftUI

/// A nota de uma pausa por modelo, por baixo da conta e antes das janelas:
/// «Paused for <model> until 18:40». Não muda números, total nem ícone: a conta
/// continua a servir os outros modelos.
struct ModelPauseNote: View {
    /// O texto da nota, com a hora como valor.
    let note: ValueLabel

    var body: some View {
        HStack(spacing: Measure.Spacing.pt4) {
            Symbol.modelPause.image
                .foregroundStyle(Symbol.modelPause.colorRole.color)
                .accessibilityHidden(true)
            ValueText(label: note, role: .detail)
                .foregroundStyle(ColorRole.secondaryText.color)
        }
        .lineLimit(1)
        .indentedUnderAccount()
        .frame(maxWidth: .infinity, minHeight: Measure.rowHeight, alignment: .leading)
        .accessibilityElement(children: .combine)
    }
}
