import SwiftUI

/// Os tempos da tabela «Movimento», em segundos. O movimento nunca desloca
/// conteúdo, e com «Reduzir movimento» ligado nada anima.
enum Motion {
    /// Ao abrir o painel.
    enum PanelOpening {
        /// As barras enchem do zero até ao valor da última consulta.
        static let barFill: TimeInterval = 0.450
        /// A cascata: o atraso de cada linha em relação à anterior.
        static let cascadeStep: TimeInterval = 0.045
        /// O limite da cascata inteira.
        static let cascadeLimit: TimeInterval = 0.600
        /// Os números contam do zero.
        static let numberCount: TimeInterval = 0.450

        /// Quanto uma linha espera para começar, pelo seu lugar entre as linhas
        /// que entram na cascata. Cada uma começa um passo depois da anterior; com
        /// linhas a mais para o limite, o passo encolhe e a última começa no limite.
        static func cascadeDelay(ofLine index: Int, among count: Int) -> TimeInterval {
            let steps = Double(max(count - 1, 1))
            let step = min(cascadeStep, cascadeLimit / steps)
            return min(Double(max(index, 0)) * step, cascadeLimit)
        }

        /// Quanto dura a abertura inteira: a cascata e o que a última linha
        /// ainda leva a encher e a contar.
        static let whole: TimeInterval = cascadeLimit + max(barFill, numberCount)

        /// A barra a encher, depois de esperar a sua vez na cascata.
        static func barFillAnimation(after delay: TimeInterval) -> Animation {
            .easeOut(duration: barFill).delay(delay)
        }

        /// O número a contar, depois de esperar a sua vez na cascata.
        static func numberCountAnimation(after delay: TimeInterval) -> Animation {
            .easeOut(duration: numberCount).delay(delay)
        }
    }

    /// Depois de «Copy Summary», no rodapé (componente «Rodapé»).
    enum SummaryCopied {
        /// Quanto tempo «Summary copied» fica no lugar de «Updated …».
        static let stay: TimeInterval = 2
    }

    /// Quando a consulta nova chega, nas linhas que mudaram.
    enum NewRefresh {
        /// A barra ressalta até ao novo valor.
        static let barBounce: TimeInterval = 0.550
        /// O número conta do valor antigo ao novo.
        static let numberCount: TimeInterval = 0.450
        /// A linha acende no realce.
        static let highlight: TimeInterval = 0.900

        /// O realce de uma linha: acende de uma vez e apaga-se a direito, da
        /// cor do papel inteira até nada.
        static let highlightLit: Double = 1
        static let highlightUnlit: Double = 0

        @KeyframesBuilder<Double> static var highlightKeyframes: some Keyframes<Double> {
            KeyframeTrack {
                MoveKeyframe(highlightLit)
                LinearKeyframe(highlightUnlit, duration: highlight)
            }
        }

        /// A barra a ressaltar até ao novo valor.
        static var barBounceAnimation: Animation { .bouncy(duration: barBounce) }

        /// O número a contar do valor antigo ao novo.
        static var numberCountAnimation: Animation { .easeOut(duration: numberCount) }
    }
}
