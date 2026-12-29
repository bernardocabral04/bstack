import SwiftUI

/// As camadas do painel. São duas: o material do sistema, que o macOS dá à
/// janela do painel, e a faixa do pool. Não há cartões nem sombras próprias.
enum PanelSurface {
    /// O que fica por baixo de uma faixa do pool presa no topo, para as linhas
    /// que passam por trás não se lerem através dela. É um material do sistema:
    /// acompanha o modo claro e o escuro e fica opaco com «Reduzir transparência».
    static let pinnedPoolBand: Material = .bar
}
