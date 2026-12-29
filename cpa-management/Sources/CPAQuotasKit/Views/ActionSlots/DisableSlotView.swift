import SwiftUI

/// O que a janela da ação mostra no lugar de desativar e reativar uma conta: a
/// confirmação, que o lugar mostra por `ActionRun.show`.
struct DisableSlotView: View {
    /// O que o ecrã do lugar guarda.
    let model: any ActionSlotModel

    var body: some View {
        if let model = model as? DisableConfirmationModel {
            DisableConfirmationView(
                confirmation: model.content, onCancel: { model.cancel() }, onConfirm: { model.confirm() })
        }
    }
}
