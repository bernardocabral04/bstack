import SwiftUI

/// A confirmação de desativar ou de reativar uma conta, na janela da ação: o
/// alvo no título, o impacto, os pools por ler, o aviso destacado quando o há,
/// e os botões. «Cancel» é o predefinido; o botão que desativa tem o texto na
/// cor da ação destrutiva.
struct DisableConfirmationView: View {
    let confirmation: DisableConfirmation
    let onCancel: () -> Void
    let onConfirm: () -> Void

    var body: some View {
        ActionWindowLayout(title: confirmation.title) {
            Text(confirmation.impact)
            if let unread = confirmation.unreadPools {
                Text(unread)
            }
            if let warning = confirmation.warning {
                ProminentWarning(text: warning)
            }
        } buttons: {
            ActionButton(role: .cancel, title: ActionWording.cancel, action: onCancel)
            if confirmation.isDestructive {
                DestructiveActionButton(title: confirmation.confirmTitle, action: onConfirm)
            } else {
                ActionButton(title: confirmation.confirmTitle, action: onConfirm)
            }
        }
    }
}

/// O botão que desativa: um botão do sistema como os outros da janela, com o
/// texto na cor da ação destrutiva. A cor vai no próprio texto, que o rótulo de
/// um botão do sistema respeita. Nunca é o predefinido.
struct DestructiveActionButton: View {
    let title: String
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Text(title)
                .foregroundStyle(ColorRole.destructiveAction.color)
                .frame(maxWidth: .infinity)
        }
    }
}

/// O aviso destacado: uma caixa com o octógono e o texto em peso médio.
struct ProminentWarning: View {
    let text: String

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: Measure.Spacing.pt6) {
            Symbol.criticalLevel.spokenImage
            Text(text)
                .font(TypeRole.actionWindowWarning.font)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(Measure.Spacing.pt8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            ColorRole.prominentWarning.color,
            in: RoundedRectangle(cornerRadius: Measure.warningBoxCornerRadius, style: .continuous))
        .accessibilityElement(children: .combine)
    }
}
