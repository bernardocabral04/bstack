import SwiftUI

/// As medidas da tabela «Medidas», em pontos.
enum Measure {
    /// Os passos de espaçamento: 2, 4, 6, 8, 12 e 16 pt.
    enum Spacing {
        static let pt2: CGFloat = 2
        static let pt4: CGFloat = 4
        static let pt6: CGFloat = 6
        static let pt8: CGFloat = 8
        static let pt12: CGFloat = 12
        static let pt16: CGFloat = 16
    }

    /// A altura de uma linha e da faixa do pool.
    static let rowHeight: CGFloat = 22
    /// A largura do painel.
    static let panelWidth: CGFloat = 360
    /// A margem lateral do painel.
    static let panelSideMargin: CGFloat = 12
    /// O que fica livre entre o painel e o fundo do ecrã: a altura acompanha o
    /// conteúdo até aqui, e só a partir daí o painel desloca (ADR 0006).
    static let panelBottomGap: CGFloat = Spacing.pt16
    /// O recuo das janelas sob a conta.
    static let windowIndent: CGFloat = 10

    /// A barra de quota, em cápsula.
    enum QuotaBar {
        static let height: CGFloat = 4
        /// O enchimento mínimo: a 5% ainda se vê um ponto.
        static let minimumFill: CGFloat = 4
    }

    /// A linha de janela, da esquerda para a direita, depois da margem e do
    /// recuo: o nome, a barra de quota no que sobra, o símbolo de nível, a
    /// percentagem e a reposição ou a idade (ADR 0006).
    enum WindowRow {
        static let nameWidth: CGFloat = 77
        static let levelSymbolWidth: CGFloat = 13
        static let percentageWidth: CGFloat = 36
        /// A reposição ou a idade. O ADR 0006 dá-lhe 92 pt; «resets Fri 09:00»
        /// mede 96,7 pt na letra do sistema, e a coluna alargou à custa da barra,
        /// que fica com 78 pt: é o recurso do facto 7 (ADR 0010).
        static let resetWidth: CGFloat = 98
        /// Entre colunas.
        static let columnSpacing: CGFloat = Spacing.pt6
    }

    /// A seta das últimas medições: aponta para baixo quando estão abertas.
    enum LastReadingsArrow {
        static let openRotation: Angle = .degrees(90)
    }

    /// A coluna do pool na faixa.
    enum PoolColumn {
        static let width: CGFloat = 4
        static let height: CGFloat = 12
        static let cornerRadius: CGFloat = 2
        /// Os três degraus: cheia, a meio e reduzida a um ponto.
        static let fullHeight: CGFloat = height
        static let halfHeight: CGFloat = 7
        static let dotHeight: CGFloat = 4
    }

    /// O ícone da barra de menus, sobre a grelha de 16 pt. A coluna é a mesma
    /// forma da coluna do pool na faixa, noutra altura.
    enum MenuBarIcon {
        static let gridSide: CGFloat = 16
        static let columnWidth: CGFloat = PoolColumn.width
        static let columnGap: CGFloat = 2
        static let cornerRadius: CGFloat = PoolColumn.cornerRadius
        /// A calha.
        static let trackHeight: CGFloat = 14
        /// Os três degraus: cheia, a meio e reduzida a um ponto.
        static let fullHeight: CGFloat = trackHeight
        static let halfHeight: CGFloat = 8
        static let dotHeight: CGFloat = 4
    }

    /// A janela da ação: as medidas da janela de alerta do macOS, lidas de um
    /// `NSAlert` no macOS 27.
    enum ActionWindow {
        static let width: CGFloat = 260
        /// O ícone da aplicação.
        static let iconSize: CGFloat = 64
        /// A margem à volta do ícone, do título e do corpo. A de cima conta-se
        /// desde o bordo da janela: a barra de título não lhe acrescenta nada.
        static let contentMargin: CGFloat = 20
        /// Entre o título e o corpo.
        static let titleBodySpacing: CGFloat = 10
    }

    /// O raio da caixa de aviso.
    static let warningBoxCornerRadius: CGFloat = 8

    /// Os símbolos: peso médio, escala pequena, cerca de 12 pt ao lado de texto
    /// de 11 a 13 pt.
    enum SymbolSize {
        static let pointSize: CGFloat = 12
        static let weight: Font.Weight = .medium
        static let scale: Image.Scale = .small
    }
}
