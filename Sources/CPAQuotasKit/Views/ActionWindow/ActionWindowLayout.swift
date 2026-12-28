import AppKit
import SwiftUI

/// A disposição da janela da ação: a de uma janela de alerta do macOS. O ícone
/// da aplicação, o título, o corpo e os botões do sistema, com as medidas do
/// alerta.
///
/// Cada fase da janela, e o ecrã de cada ação, compõe-se com ela: só muda o que
/// vai no corpo e nos botões.
struct ActionWindowLayout<Content: View, Buttons: View>: View {
    /// O símbolo antes do título: só o resultado e a ação interrompida o levam.
    var mark: ActionResult.Mark?
    let title: String
    @ViewBuilder let content: Content
    @ViewBuilder let buttons: Buttons

    var body: some View {
        VStack(alignment: .leading, spacing: Measure.Spacing.pt16) {
            VStack(alignment: .leading, spacing: 0) {
                Image(nsImage: NSApplication.shared.applicationIconImage)
                    .resizable()
                    .frame(width: Measure.ActionWindow.iconSize, height: Measure.ActionWindow.iconSize)
                    // O ícone não diz nada que o título não diga.
                    .accessibilityHidden(true)
                    .padding(.bottom, Measure.Spacing.pt16)
                HStack(alignment: .firstTextBaseline, spacing: Measure.Spacing.pt6) {
                    if let mark {
                        ActionMark(mark: mark)
                    }
                    Text(title)
                        .font(TypeRole.actionWindowTitle.font)
                        .foregroundStyle(ColorRole.primaryText.color)
                        .accessibilityAddTraits(.isHeader)
                }
                .padding(.bottom, Measure.ActionWindow.titleBodySpacing)
                VStack(alignment: .leading, spacing: Measure.Spacing.pt8) {
                    content
                }
                .font(TypeRole.actionWindowBody.font)
                .foregroundStyle(ColorRole.primaryText.color)
            }
            .padding(.horizontal, Measure.ActionWindow.contentMargin - Measure.Spacing.pt16)
            HStack(spacing: Measure.Spacing.pt8) {
                buttons
            }
            .controlSize(.large)
        }
        .fixedSize(horizontal: false, vertical: true)
        .padding(.top, Measure.ActionWindow.contentMargin)
        .padding([.horizontal, .bottom], Measure.Spacing.pt16)
        .frame(width: Measure.ActionWindow.width, alignment: .leading)
    }
}

/// O símbolo antes do título do resultado: o visto, o triângulo ou o octógono.
struct ActionMark: View {
    let mark: ActionResult.Mark

    var body: some View {
        switch mark {
        case .done: Symbol.done.spokenImage
        case .notDone: Symbol.attentionLevel.spokenImage
        case .notRestored: Symbol.criticalLevel.spokenImage
        }
    }
}

/// Um botão da janela da ação: um botão do sistema, a toda a largura que lhe cabe.
struct ActionButton: View {
    /// Que botão é, quando pode ser o predefinido; `nil` num que nunca o é.
    var role: ActionButtonRole?
    let title: String
    let action: () -> Void

    /// O predefinido da fase, que `ActionButtonRole` escolhe: o que o Enter
    /// carrega.
    @Environment(\.defaultActionButtonRole) private var defaultButton

    var body: some View {
        Button(action: action) {
            Text(title).frame(maxWidth: .infinity)
        }
        .keyboardShortcut(role != nil && role == defaultButton ? .defaultAction : nil)
    }
}

/// Os passos da janela da ação: cada um com uma roda enquanto corre e o visto
/// quando acaba.
struct ActionStepList: View {
    let steps: [ActionStep]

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
                    Text(ActionWording.step(step.kind))
                }
                .accessibilityElement(children: .combine)
            }
        }
    }
}
