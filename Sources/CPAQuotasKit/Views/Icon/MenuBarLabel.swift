import SwiftUI

/// O que a app mostra na barra de menus: o ícone e, com dados fictícios, a
/// palavra «Sample» ao lado, para distinguir a app de teste da verdadeira com o
/// painel fechado. Não sabe quem o aloja.
public struct MenuBarLabel: View {
    private let levels: [Pool: PoolLevel]
    private let isSampleData: Bool

    /// - Parameters:
    ///   - levels: o nível de cada pool, tal como as regras o dão.
    ///   - isSampleData: a app corre com dados fictícios.
    public init(levels: [Pool: PoolLevel], isSampleData: Bool) {
        self.levels = levels
        self.isSampleData = isSampleData
    }

    public var body: some View {
        HStack(spacing: Measure.Spacing.pt4) {
            IconImage(levels: levels)
                .equatable()
                .accessibilityLabel("CPA Quotas")
            if isSampleData {
                Text("Sample")
            }
        }
        .accessibilityElement(children: .combine)
    }
}

/// A imagem do ícone. Só se gera outra quando o nível de um pool muda.
private struct IconImage: View, Equatable {
    let levels: [Pool: PoolLevel]

    var body: some View {
        Image(nsImage: MenuBarIcon.image(levels: levels))
    }
}
