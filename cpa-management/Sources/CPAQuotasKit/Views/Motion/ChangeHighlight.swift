import SwiftUI

/// A consulta de que o painel mostra os valores: a hora da última atualização e
/// a da última consulta falhada. Muda quando chega uma consulta nova, e só então.
struct RefreshStamp: Hashable, Sendable {
    let updatedAt: Date?
    let failedAt: Date?
}

extension EnvironmentValues {
    /// A consulta de que o painel mostra os valores.
    @Entry var refreshStamp = RefreshStamp(updatedAt: nil, failedAt: nil)
}

extension View {
    /// Acende a linha no realce, um instante, quando uma consulta nova muda o
    /// que ela mostra. As outras linhas ficam paradas; o que muda só com o
    /// relógio não acende nada, e com «Reduzir movimento» ligado nenhuma acende.
    /// - Parameter shown: o que a linha mostra da consulta.
    func highlightsChange(of shown: some Equatable) -> some View {
        modifier(ChangeHighlight(shown: shown))
    }
}

private struct ChangeHighlight<Shown: Equatable>: ViewModifier {
    let shown: Shown

    @Environment(\.refreshStamp) private var stamp
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    /// Quantas vezes a linha mudou com uma consulta: cada uma acende o realce.
    @State private var changes = 0

    /// O que a linha mostra e a consulta de onde vem, vistos juntos: a linha
    /// só mudou «numa atualização» quando mudam os dois de uma vez.
    private struct Seen: Equatable {
        let shown: Shown
        let stamp: RefreshStamp
    }

    func body(content: Content) -> some View {
        content
            .background {
                ColorRole.highlight.color
                    .keyframeAnimator(initialValue: Motion.NewRefresh.highlightUnlit, trigger: changes) {
                        highlight, opacity in
                        highlight.opacity(opacity)
                    } keyframes: { _ in
                        Motion.NewRefresh.highlightKeyframes
                    }
                    .accessibilityHidden(true)
            }
            .onChange(of: Seen(shown: shown, stamp: stamp)) { old, new in
                if old.shown != new.shown, old.stamp != new.stamp, !reduceMotion { changes += 1 }
            }
    }
}
