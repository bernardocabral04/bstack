import SwiftUI

/// A barra de quota: uma cápsula sobre a calha, com o comprimento proporcional
/// à quota restante. A 5% ainda se vê um ponto; a 0% fica só a calha. Vem sempre
/// com o seu número ao lado, e é por ele que se lê.
@Animatable
struct QuotaBar: View {
    /// A quota restante, de 0 a 100, tal como o provider a mediu; enquanto a
    /// barra se move, o valor por onde ela passa.
    var remainingPercent: Double
    /// A cor do enchimento: a do nível, ou a de uma medição que não é atual.
    @AnimatableIgnored var colorRole: ColorRole

    /// A quota restante por inteiro.
    private static let fullPercent: Double = 100

    var body: some View {
        GeometryReader { geometry in
            ZStack(alignment: .leading) {
                Capsule().fill(ColorRole.track.color)
                if remainingPercent > 0 {
                    Capsule()
                        .fill(colorRole.color)
                        .frame(width: fillWidth(in: geometry.size.width))
                }
            }
        }
        .frame(height: Measure.QuotaBar.height)
        .accessibilityHidden(true)
    }

    private func fillWidth(in trackWidth: CGFloat) -> CGFloat {
        // Ao ressaltar, o valor pode passar um instante dos extremos.
        let share = min(max(remainingPercent, 0), Self.fullPercent) / Self.fullPercent
        return min(max(trackWidth * share, Measure.QuotaBar.minimumFill), trackWidth)
    }
}
