import SwiftUI

/// O botão do menu da conta: o «…» no fim da linha de uma conta. Tem um lugar
/// reservado, por isso nada muda de sítio quando aparece, e só se vê ao passar o
/// cursor na linha ou com o foco do teclado.
///
/// Uma linha sem comandos a oferecer fica só com o lugar.
struct AccountMenuButton: View {
    let account: Account
    /// O cursor está sobre a linha da conta.
    let isRowHovered: Bool

    @Environment(\.accountActions) private var actions
    @FocusState private var isFocused: Bool

    var body: some View {
        Group {
            if let actions, case let offer = actions.offer(account), !offer.isEmpty {
                Menu {
                    AccountMenuItems(offer: offer) { actions.start($0, account) }
                } label: {
                    Symbol.accountMenu.spokenImage
                }
                .menuStyle(.borderlessButton)
                .menuIndicator(.hidden)
                .fixedSize()
                .focused($isFocused)
                // Invisível, continua a receber o foco do teclado: é com ele que aparece.
                .opacity(isRowHovered || isFocused ? 1 : 0)
            }
        }
        .frame(width: Self.placeWidth, height: Measure.rowHeight)
    }

    /// O lugar reservado no fim da linha: um quadrado com a altura da linha.
    static let placeWidth = Measure.rowHeight
}

extension View {
    /// O clique direito na linha de uma conta abre o mesmo menu que o botão «…».
    func accountContextMenu(for account: Account, actions: AccountActions?) -> some View {
        contextMenu {
            if let actions, case let offer = actions.offer(account), !offer.isEmpty {
                AccountMenuItems(offer: offer) { actions.start($0, account) }
            }
        }
    }
}
