import SwiftUI

/// A coluna do pool na faixa: a forma que tem no ícone da barra de menus, noutra
/// medida, com a cor do semáforo sobre a calha da coluna. Apagada, é só a calha.
struct PoolColumn: View {
    let level: PoolLevel

    var body: some View {
        ZStack(alignment: .bottom) {
            shape.fill(ColorRole.columnTrack.color)
            if let step {
                shape.fill(step.colorRole.color)
                    .frame(height: step.height)
            }
        }
        .frame(width: Measure.PoolColumn.width, height: Measure.PoolColumn.height)
        // A forma repete o que as linhas do pool dizem por palavras e símbolos.
        .accessibilityHidden(true)
    }

    private var shape: RoundedRectangle {
        RoundedRectangle(cornerRadius: Measure.PoolColumn.cornerRadius)
    }

    /// O degrau do nível, assente no fundo da calha: cheia, a meio ou reduzida a
    /// um ponto. «Sem dados atuais» não tem degrau.
    private var step: (height: CGFloat, colorRole: ColorRole)? {
        switch level {
        case .normal: (Measure.PoolColumn.fullHeight, .headroom)
        case .attention: (Measure.PoolColumn.halfHeight, .attention)
        case .critical: (Measure.PoolColumn.dotHeight, .critical)
        case .noCurrentData: nil
        }
    }
}
