import SwiftUI

/// O que a janela da ação mostra no lugar de reautenticar uma conta: a conta
/// com que se tem de entrar e a espera do início de sessão.
struct ReauthenticateSlotView: View {
    /// O que o ecrã do lugar guarda.
    let model: any ActionSlotModel

    var body: some View {
        if let model = model as? ReauthenticateModel {
            ReauthenticateScreen(model: model)
        }
    }
}
