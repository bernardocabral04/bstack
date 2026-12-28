import SwiftUI

/// O que uma linha desenha de um número enquanto ele se move: o valor da barra
/// e o do número andam cada um ao seu tempo.
struct MovingQuota: Hashable, Sendable {
    let bar: Double
    let number: Double
    /// De onde o número está a contar; igual ao número quando está parado. Quem
    /// escreve o número num lugar de largura variável guarda-lhe o lugar pelo
    /// mais largo entre a partida e a chegada.
    let origin: Double
}

extension EnvironmentValues {
    /// O painel acabou de abrir e a cascata de abertura ainda decorre. Uma
    /// linha que só aparece depois já vem com o seu valor.
    @Entry var panelIsOpening = true
}

/// Dá movimento ao número de uma linha, sem a deslocar. Ao abrir o painel, a
/// barra enche e o número conta do zero, à vez da linha na cascata; quando uma
/// consulta nova traz outro valor, a barra ressalta e o número conta do antigo
/// ao novo. Com «Reduzir movimento» ligado os valores trocam de uma vez.
struct AnimatedQuota<Content: View>: View {
    private let value: Double
    private let cascade: CascadeLine?
    private let content: (MovingQuota) -> Content

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.panelIsOpening) private var panelIsOpening
    @State private var bar: Double
    @State private var number: Double
    @State private var origin: Double
    /// A linha está à vista. Com o painel fechado fica no zero, para a abertura
    /// seguinte partir daí mesmo que uma consulta mude o valor entretanto.
    @State private var isShown = false
    /// Quantas contagens já começaram: só a última diz que o número chegou.
    @State private var counts = 0

    /// - Parameters:
    ///   - value: o valor que as regras dão.
    ///   - cascade: o lugar da linha na cascata de abertura; `nil` numa linha
    ///     que não entra nela e aparece já com o seu valor.
    ///   - content: a linha, com os valores a desenhar em cada instante.
    init(value: Double, cascade: CascadeLine?, @ViewBuilder content: @escaping (MovingQuota) -> Content) {
        self.value = value
        self.cascade = cascade
        self.content = content
        let start = cascade == nil ? value : 0
        _bar = State(initialValue: start)
        _number = State(initialValue: start)
        _origin = State(initialValue: start)
    }

    var body: some View {
        content(
            reduceMotion
                ? MovingQuota(bar: value, number: value, origin: value)
                : MovingQuota(bar: bar, number: number, origin: origin)
        )
        .onAppear { open() }
        .onDisappear { close() }
        .onChange(of: value) { _, new in move(to: new) }
    }

    /// A linha apareceu: com o painel a abrir, enche e conta do zero à sua vez;
    /// se só aparece depois, já vem com o seu valor.
    private func open() {
        isShown = true
        guard let cascade, panelIsOpening, !reduceMotion else {
            place(value)
            return
        }
        origin = 0
        withAnimation(Motion.PanelOpening.barFillAnimation(after: cascade.delay)) { bar = value }
        count(to: value, with: Motion.PanelOpening.numberCountAnimation(after: cascade.delay))
    }

    /// O painel fechou: a abertura seguinte volta a partir do zero.
    private func close() {
        isShown = false
        if cascade != nil { place(0) }
    }

    /// Uma consulta nova trouxe outro valor.
    private func move(to new: Double) {
        guard isShown else {
            // Fechada, uma linha da cascata espera no zero pela abertura.
            if cascade == nil { place(new) }
            return
        }
        guard !reduceMotion else {
            place(new)
            return
        }
        origin = number
        withAnimation(Motion.NewRefresh.barBounceAnimation) { bar = new }
        count(to: new, with: Motion.NewRefresh.numberCountAnimation)
    }

    /// Põe o valor de uma vez, sem movimento.
    private func place(_ value: Double) {
        counts += 1
        bar = value
        number = value
        origin = value
    }

    /// Conta até ao valor; quando chega, o número deixa de ter partida.
    private func count(to target: Double, with animation: Animation) {
        counts += 1
        let count = counts
        withAnimation(animation) {
            number = target
        } completion: {
            if counts == count { origin = target }
        }
    }
}

/// Um número que conta: enquanto o valor anda, o texto escreve cada valor por
/// onde passa. Quem o usa dá-lhe uma largura fixa, para nada mudar de sítio.
@Animatable
struct CountingNumber: View {
    private var value: Double
    @AnimatableIgnored private var text: (Double) -> Text

    init(_ value: Double, text: @escaping (Double) -> Text) {
        self.value = value
        self.text = text
    }

    var body: some View {
        text(value)
    }
}
