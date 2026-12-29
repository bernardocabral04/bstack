import SwiftUI

/// Como o rodapé diz que a consulta decorre. Com movimento, o símbolo de
/// atualizar roda e o texto não muda; com «Reduzir movimento» ligado nada
/// anima, e é «Updating…» que o diz, no lugar de «Updated 17:58» (ADR 0010).
enum RefreshIndication: Hashable, Sendable {
    case none
    case spinningSymbol
    case updatingText

    /// O que se escreve no lugar de «Updated …».
    static let updating = "Updating…"

    /// Se o símbolo de atualizar se oferece, aceso. Fica apagado enquanto a
    /// consulta decorre e nos 10 s em que um pedido não lança outra: em nenhum
    /// dos dois casos um clique lançava uma consulta.
    /// - Parameter canRequest: há a quem pedir, e um pedido lançava uma consulta.
    static func offersRefresh(isRefreshing: Bool, canRequest: Bool) -> Bool {
        canRequest && !isRefreshing
    }

    init(isRefreshing: Bool, reduceMotion: Bool) {
        self =
            if !isRefreshing { .none } else if reduceMotion { .updatingText } else { .spinningSymbol }
    }
}

/// O símbolo de atualizar: roda enquanto a consulta decorre e fica parado com
/// «Reduzir movimento» ligado.
struct RefreshSymbol: View {
    let isRefreshing: Bool

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        Symbol.refresh.image
            .symbolEffect(
                .rotate, options: .repeat(.continuous),
                isActive: RefreshIndication(isRefreshing: isRefreshing, reduceMotion: reduceMotion) == .spinningSymbol)
    }
}
