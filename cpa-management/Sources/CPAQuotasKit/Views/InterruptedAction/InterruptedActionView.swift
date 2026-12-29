import SwiftUI

/// A ação interrompida, na janela da ação: o que ficou a meio e quando, os dois
/// quadros lado a lado, «Now» e «Before the action», e os dois gestos.
///
/// «Keep As Is» é o predefinido; «Restore Previous State» fica apagado quando
/// não há nada a repor, e leva a cor da ação destrutiva quando repor desativa
/// uma conta, com o aviso destacado se nenhuma conta do provider ficar a poder
/// servir no pool. Nenhum é automático, e o Esc não escolhe nenhum.
struct InterruptedActionView: View {
    let interrupted: InterruptedAction
    let onKeepAsIs: () -> Void
    let onRestore: () -> Void

    @Environment(\.locale) private var locale
    @Environment(\.timeZone) private var timeZone

    var body: some View {
        // O triângulo: uma ação que não se fez até ao fim.
        ActionWindowLayout(mark: .notDone, title: InterruptedWording.title) {
            if let sentence = InterruptedWording.sentence(
                of: interrupted, in: RegionSettings(locale: locale, timeZone: timeZone))
            {
                Text(sentence)
            }
            let frames = InterruptedWording.frames(of: interrupted)
            HStack(alignment: .top, spacing: Measure.Spacing.pt12) {
                StateFrame(title: InterruptedWording.now, lines: frames.now)
                StateFrame(title: InterruptedWording.before, lines: frames.before)
            }
            if let warning = interrupted.warning {
                ProminentWarning(text: warning)
            }
        } buttons: {
            // Os títulos não cabem lado a lado: como num alerta do sistema, os
            // botões ficam um por cima do outro, com o predefinido em cima.
            VStack(spacing: Measure.Spacing.pt8) {
                ActionButton(role: .keepAsIs, title: InterruptedWording.keepAsIs, action: onKeepAsIs)
                if interrupted.restoreIsDestructive {
                    // Repor uma reativação desativa a conta.
                    DestructiveActionButton(title: InterruptedWording.restore, action: onRestore)
                } else {
                    ActionButton(title: InterruptedWording.restore, action: onRestore)
                        .disabled(!interrupted.canRestore)
                }
            }
        }
    }
}

/// A ação interrompida com o pool alvo por ler: «An action was interrupted», a
/// frase da ação e o que o caminho comum diz dessa razão, como «Work did not
/// answer. Nothing was written.». Sem quadros nem gestos de repor: só «Done»,
/// que fecha sem decidir, e a app volta a perguntar no arranque seguinte.
struct InterruptedActionNotReadView: View {
    let notRead: InterruptedActionNotRead
    /// O corpo, depois da frase: o texto da razão, com as palavras do painel.
    let reason: String
    let onDone: () -> Void

    @Environment(\.locale) private var locale
    @Environment(\.timeZone) private var timeZone

    var body: some View {
        ActionWindowLayout(mark: .notDone, title: InterruptedWording.title) {
            if let sentence = InterruptedWording.sentence(
                of: notRead.entry, readAt: notRead.readAt, in: RegionSettings(locale: locale, timeZone: timeZone))
            {
                Text(sentence)
            }
            Text(reason)
        } buttons: {
            ActionButton(role: .done, title: ActionWording.done, action: onDone)
        }
    }
}

/// Um dos dois quadros: o título em texto secundário e o estado por baixo.
struct StateFrame: View {
    let title: String
    let lines: [String]

    var body: some View {
        VStack(alignment: .leading, spacing: Measure.Spacing.pt2) {
            Text(title)
                .foregroundStyle(ColorRole.secondaryText.color)
                .accessibilityAddTraits(.isHeader)
            ForEach(Array(lines.enumerated()), id: \.offset) { _, line in
                Text(line).fixedSize(horizontal: false, vertical: true)
            }
        }
        .frame(maxWidth: .infinity, alignment: .topLeading)
        .accessibilityElement(children: .combine)
    }
}
