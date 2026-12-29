import SwiftUI

/// O ecrã de reautenticar na janela da ação. Não tem confirmação além do gesto:
/// diz a conta, o provider e o pool antes de começar e, logo que o pool confirma
/// a conta, os passos da espera. Com a porta de retorno ocupada, pede o endereço
/// colado.
///
/// «Cancel» abandona e é o botão predefinido, exceto com o campo à vista e
/// texto colado, em que Return carrega em «Continue». Enquanto se verifica, a
/// ação corre e a janela não tem botões.
struct ReauthenticateScreen: View {
    @Bindable var model: ReauthenticateModel

    var body: some View {
        ActionWindowLayout(title: ReauthenticateWording.title(model.account)) {
            Text(ReauthenticateWording.signInAs(model.account))
            if !model.steps.isEmpty {
                ReauthenticationStepList(steps: model.steps)
            }
            if let port = model.occupiedPort, model.canCancel {
                Text(ReauthenticateWording.portInUse(port))
                TextField(text: $model.pastedAddress) { EmptyView() }
                    .textFieldStyle(.roundedBorder)
            }
        } buttons: {
            if model.canCancel {
                ActionButton(role: .cancel, title: ActionWording.cancel) { model.cancel() }
                if model.occupiedPort != nil {
                    ActionButton(role: .continue, title: ReauthenticateWording.continue) {
                        model.continueWithPastedAddress()
                    }
                        .disabled(!model.canContinue)
                }
            }
        }
    }
}

/// Os passos da espera: cada um com uma roda enquanto corre e o visto quando acaba.
struct ReauthenticationStepList: View {
    let steps: [ReauthenticationStep]

    var body: some View {
        VStack(alignment: .leading, spacing: Measure.Spacing.pt6) {
            ForEach(Array(steps.enumerated()), id: \.offset) { _, step in
                HStack(spacing: Measure.Spacing.pt6) {
                    Group {
                        if step.isDone {
                            Symbol.done.silentImage
                        } else {
                            ProgressView().controlSize(.small)
                        }
                    }
                    .frame(width: Measure.Spacing.pt16, height: Measure.Spacing.pt16)
                    Text(step.text)
                }
                .accessibilityElement(children: .combine)
            }
        }
    }
}
