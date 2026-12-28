import SwiftUI

extension View {
    /// Prende a faixa do pool no topo do painel enquanto o seu pool passa por
    /// ele: com o painel a deslocar, a faixa fica à vista até o pool acabar.
    /// Não desloca nada: a faixa guarda o seu lugar na coluna, e só o desenho anda.
    /// - Parameter poolHeight: a altura do pool inteiro, faixa incluída.
    func pinnedAtTop(ofPoolWithHeight poolHeight: CGFloat) -> some View {
        modifier(PinnedPoolBand(poolHeight: poolHeight))
    }
}

private struct PinnedPoolBand: ViewModifier {
    let poolHeight: CGFloat

    func body(content: Content) -> some View {
        content
            .visualEffect { [poolHeight] band, geometry in
                band.offset(y: pinnedTravel(of: geometry, poolHeight: poolHeight))
            }
            // O fundo fica fora do efeito da faixa, para medir o seu próprio
            // lugar: só se vê com a faixa presa, quando há linhas por trás dela.
            .background {
                Rectangle()
                    .fill(PanelSurface.pinnedPoolBand)
                    .visualEffect { [poolHeight] backing, geometry in
                        let travel = pinnedTravel(of: geometry, poolHeight: poolHeight)
                        return backing.offset(y: travel).opacity(travel > 0 ? 1 : 0)
                    }
            }
            // Por cima das linhas do seu pool.
            .zIndex(1)
    }
}

/// Quanto a faixa desce em relação ao seu lugar para ficar no topo do que se vê:
/// o que o seu pool já subiu para lá do topo, sem sair do pool.
private nonisolated func pinnedTravel(of band: GeometryProxy, poolHeight: CGFloat) -> CGFloat {
    let scrolledPast = -band.frame(in: .scrollView(axis: .vertical)).minY
    return min(max(scrolledPast, 0), max(poolHeight - band.size.height, 0))
}
