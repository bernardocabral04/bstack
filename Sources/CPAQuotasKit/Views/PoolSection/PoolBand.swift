import SwiftUI

/// A faixa do pool: abre cada pool, de margem a margem, com a coluna do pool tal
/// como está no ícone e o nome do pool. O estado do pool inteiro escreve-se à
/// direita, com o símbolo de nível; um pool lido não diz nada.
struct PoolBand: View {
    let pool: Pool
    let level: PoolLevel
    /// O estado do pool inteiro, tal como as regras o dão; `nil` num pool lido.
    let state: PoolStateLabel?

    var body: some View {
        HStack(spacing: Measure.Spacing.pt6) {
            PoolColumn(level: level)
            Text(pool.name)
                .font(TypeRole.poolOrProviderName.font)
                .foregroundStyle(ColorRole.secondaryText.color)
            Spacer(minLength: 0)
            if let state {
                HStack(spacing: Measure.Spacing.pt4) {
                    // O estado está escrito ao lado: é ele que se lê.
                    state.symbol.silentImage
                    ValueText(label: state.label, role: .detail)
                        .foregroundStyle(ColorRole.primaryText.color)
                }
                // O estado lê-se sempre inteiro.
                .fixedSize()
                .layoutPriority(1)
            }
        }
        .lineLimit(1)
        .padding(.horizontal, Measure.panelSideMargin)
        .frame(height: Measure.rowHeight)
        .background(ColorRole.poolBand.color)
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isHeader)
    }
}
