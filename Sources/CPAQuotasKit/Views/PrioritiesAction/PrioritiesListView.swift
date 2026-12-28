import SwiftUI

/// O ecrã de mudar prioridades na janela da ação: a linha de ajuda e a lista das
/// prioridades, com «Cancel», o predefinido, e «Change Priorities», apagado
/// enquanto a ordem for a de agora. Não há confirmação à parte nem quadro de
/// antes e depois. Desenha o que a lista diz e não calcula ordem nenhuma.
struct PrioritiesListView: View {
    let list: PrioritiesList

    var body: some View {
        ActionWindowLayout(title: PrioritiesWording.title(of: list.provider, in: list.pool)) {
            Text(PrioritiesWording.help)
            VStack(alignment: .leading, spacing: 0) {
                ForEach(Array(list.accounts.enumerated()), id: \.element.credentialName) { index, account in
                    if index > 0 {
                        PrioritiesJoint(joint: list.joints[index - 1]) { list.toggleJoint(index - 1) }
                    }
                    PrioritiesRow(
                        account: account,
                        canMoveUp: list.canMoveUp(index),
                        canMoveDown: list.canMoveDown(index),
                        onMoveUp: { list.moveUp(index) },
                        onMoveDown: { list.moveDown(index) })
                }
            }
        } buttons: {
            ActionButton(role: .cancel, title: ActionWording.cancel) { list.cancel() }
            ActionButton(title: PrioritiesWording.change) { list.change() }
                .disabled(!list.canChange)
        }
    }
}

/// Uma conta da lista das prioridades: o endereço mascarado, o estado quando não
/// pode servir, e as setas para subir e descer.
struct PrioritiesRow: View {
    let account: Account
    let canMoveUp: Bool
    let canMoveDown: Bool
    let onMoveUp: () -> Void
    let onMoveDown: () -> Void

    var body: some View {
        HStack(spacing: Measure.Spacing.pt4) {
            Text(PrioritiesWording.account(account))
                // Como na linha da conta do painel: uma conta desativada fica em texto secundário.
                .font((isDisabled ? TypeRole.accountDisabled : TypeRole.account).font)
                .foregroundStyle((isDisabled ? ColorRole.secondaryText : ColorRole.primaryText).color)
                .lineLimit(1)
                .truncationMode(.middle)
            Spacer(minLength: Measure.Spacing.pt8)
            arrow(.moveUp, enabled: canMoveUp, action: onMoveUp)
            arrow(.moveDown, enabled: canMoveDown, action: onMoveDown)
        }
        .frame(minHeight: Measure.rowHeight)
    }

    private var isDisabled: Bool { account.state == .disabled }

    /// Uma seta: na cor do símbolo, e lida pelo VoiceOver pelas suas palavras.
    private func arrow(_ symbol: Symbol, enabled: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            symbol.spokenImage
        }
        .buttonStyle(.borderless)
        .disabled(!enabled)
    }
}

/// A junta entre duas contas seguidas: uma cápsula que alterna entre «then» e
/// «alternates with».
struct PrioritiesJoint: View {
    let joint: PrioritiesList.Joint
    let onToggle: () -> Void

    var body: some View {
        Button(action: onToggle) {
            Text(PrioritiesWording.joint(joint))
                .font(TypeRole.detail.font)
                .foregroundStyle(ColorRole.secondaryText.color)
                .padding(.horizontal, Measure.Spacing.pt8)
                .padding(.vertical, Measure.Spacing.pt2)
                .background(Capsule().fill(ColorRole.track.color))
                .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .padding(.leading, Measure.Spacing.pt12)
        .padding(.vertical, Measure.Spacing.pt2)
    }
}
