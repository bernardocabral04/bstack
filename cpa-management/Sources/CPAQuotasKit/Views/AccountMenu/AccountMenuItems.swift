import SwiftUI

/// O que o menu da conta tem dentro: um menu do sistema, com os comandos por
/// extenso e sem símbolos. Um comando indisponível fica apagado, com a razão por
/// baixo em letra pequena; uma razão que vale para o pool inteiro vem uma só
/// vez, numa linha no fim.
///
/// O botão «…» e o clique direito na linha mostram este mesmo conteúdo.
struct AccountMenuItems: View {
    let offer: AccountMenuOffer
    /// O gesto: o comando escolhido.
    let onChoose: (AccountCommand) -> Void

    var body: some View {
        ForEach(offer.items) { item in
            if item.followsSeparator {
                Divider()
            }
            Button {
                onChoose(item.command)
            } label: {
                Text(item.title)
                // A segunda linha de um comando de menu: a razão por baixo.
                if let reason = item.reason {
                    Self.reason(reason)
                }
            }
            .disabled(!item.isEnabled)
        }
        if let reason = offer.poolReason {
            // Um texto solto num menu do sistema é uma linha apagada.
            Self.reason(reason)
        }
    }

    private static func reason(_ text: String) -> some View {
        Text(text)
            .font(TypeRole.menuReason.font)
            .foregroundStyle(ColorRole.secondaryText.color)
    }
}
