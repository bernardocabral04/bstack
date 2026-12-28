import AppKit
import SwiftUI

/// Keep the segmented control for short lists. A menu makes every other
/// configuration reachable without widening the panel.
struct PoolTabBar: View {
    let tabs: [PoolTab]
    @Binding var chosen: Pool

    nonisolated static func usesMenu(names: [String]) -> Bool {
        names.count > 3 || names.contains { $0.count > 10 }
    }

    var body: some View {
        Group {
            if tabs.isEmpty {
                Text("No pools configured").foregroundStyle(.secondary)
            } else if Self.usesMenu(names: tabs.map(\.name)) {
                Menu {
                    Picker("Pool", selection: $chosen) {
                        ForEach(tabs, id: \.pool) { tab in
                            Text(tab.spokenLabel).tag(tab.pool)
                        }
                    }
                } label: {
                    HStack {
                        Text(chosen.name).lineLimit(1).truncationMode(.middle)
                        Spacer()
                        if let mark = strongestMark {
                            Image(systemName: mark.rawValue)
                                .foregroundStyle(mark.colorRole.color)
                                .accessibilityLabel(mark.spokenText ?? "Pool status")
                        }
                    }
                }
                .help("Choose a pool · " + chosen.name)
            } else {
                PoolSegments(tabs: tabs, chosen: $chosen)
            }
        }
        .padding(.horizontal, Measure.panelSideMargin)
        .padding(.top, Measure.panelSideMargin)
        .padding(.bottom, Measure.Spacing.pt8)
    }

    private var strongestMark: Symbol? {
        let marks = Set(tabs.compactMap(\.mark))
        return [Symbol.criticalLevel, .attentionLevel, .oldReading].first(where: marks.contains)
    }
}

/// O controlo segmentado do AppKit: o do SwiftUI parte um nome e um símbolo em
/// dois segmentos e desenha o símbolo sem a sua cor.
private struct PoolSegments: NSViewRepresentable {
    let tabs: [PoolTab]
    @Binding var chosen: Pool

    func makeCoordinator() -> Coordinator {
        Coordinator(chosen: $chosen)
    }

    func makeNSView(context: Context) -> PoolSegmentsView {
        let view = PoolSegmentsView(frame: .zero)
        let control = view.control
        control.trackingMode = .selectOne
        control.segmentDistribution = .fillEqually
        // O controlo põe a imagem de um segmento antes do nome. Para o símbolo
        // ficar depois dele, a app dispõe o controlo da direita para a esquerda,
        // e compensa a ordem dos segmentos (`PoolSegmentsView.segment(at:)`).
        control.userInterfaceLayoutDirection = .rightToLeft
        control.target = context.coordinator
        control.action = #selector(Coordinator.choose(_:))
        return view
    }

    func updateNSView(_ view: PoolSegmentsView, context: Context) {
        context.coordinator.chosen = $chosen
        context.coordinator.pools = view.show(tabs, chosen: chosen)
    }

    /// A largura toda que o painel dá, com a altura do controlo.
    func sizeThatFits(_ proposal: ProposedViewSize, nsView view: PoolSegmentsView, context: Context) -> CGSize? {
        let natural = view.intrinsicContentSize
        return CGSize(width: proposal.width ?? natural.width, height: natural.height)
    }

    @MainActor
    final class Coordinator: NSObject {
        var chosen: Binding<Pool>
        /// O pool de cada segmento, pelo índice do segmento.
        var pools: [Pool] = []

        init(chosen: Binding<Pool>) {
            self.chosen = chosen
        }

        @objc func choose(_ control: NSSegmentedControl) {
            guard pools.indices.contains(control.selectedSegment) else { return }
            chosen.wrappedValue = pools[control.selectedSegment]
        }
    }
}

/// O controlo segmentado do sistema, dentro de uma vista que diz ao VoiceOver o
/// que ele lê de cada segmento. O controlo lê só o nome, sem o símbolo, e pela
/// ordem dos índices, que é a inversa da que se vê, porque a app o dispõe da
/// direita para a esquerda; e não deixa trocar o que lê. Aqui os segmentos leem-se como se veem, da
/// esquerda para a direita, com o símbolo, e escolhem-se como com o rato.
///
/// O painel atualiza-se a cada segundo enquanto está aberto: o controlo e os
/// elementos do VoiceOver só mudam quando um separador muda, e o cursor do
/// VoiceOver fica onde estava.
final class PoolSegmentsView: NSView {
    let control = NSSegmentedControl()

    /// Os separadores que o controlo mostra, pela ordem em que se veem.
    private var shown: [PoolTab] = []
    /// Um elemento do VoiceOver por separador, pela ordem em que se veem.
    private var elements: [PoolSegmentElement] = []

    override init(frame: NSRect) {
        super.init(frame: frame)
        control.frame = bounds
        control.autoresizingMask = [.width, .height]
        addSubview(control)
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("os separadores não se leem de um ficheiro")
    }

    override var intrinsicContentSize: NSSize { control.intrinsicContentSize }

    /// O índice do segmento que se vê numa posição, a contar da esquerda. A app
    /// dispõe o controlo da direita para a esquerda, só para o símbolo ficar
    /// depois do nome, e por isso o índice 0 fica à direita. A conta vale nos
    /// dois sentidos: dá também a posição de um índice.
    nonisolated static func segment(at position: Int, among count: Int) -> Int {
        count - 1 - position
    }

    /// Mostra os separadores, pela ordem fixa, com o escolhido.
    /// - Returns: o pool de cada segmento, pelo índice do segmento.
    func show(_ tabs: [PoolTab], chosen: Pool) -> [Pool] {
        // Os separadores vêm pela ordem em que se veem; cada um vai para o
        // segmento dessa posição.
        let segments = tabs.indices.map { tabs[Self.segment(at: $0, among: tabs.count)] }
        if tabs != shown {
            control.segmentCount = segments.count
            for (index, tab) in segments.enumerated() {
                control.setLabel(tab.name, forSegment: index)
                control.setImage(tab.mark?.segmentImage, forSegment: index)
                control.setImageScaling(.scaleNone, forSegment: index)
            }
            if elements.count != tabs.count {
                elements = tabs.indices.map {
                    PoolSegmentElement(view: self, segment: Self.segment(at: $0, among: tabs.count))
                }
            }
            for (element, tab) in zip(elements, tabs) {
                element.setAccessibilityLabel(tab.spokenLabel)
            }
            shown = tabs
        }
        let selected = segments.firstIndex { $0.pool == chosen } ?? -1
        if control.selectedSegment != selected {
            control.selectedSegment = selected
            NSAccessibility.post(element: self, notification: .valueChanged)
        }
        return segments.map(\.pool)
    }

    override func isAccessibilityElement() -> Bool { true }
    override func accessibilityRole() -> NSAccessibility.Role? { .radioGroup }
    override func accessibilityChildren() -> [Any]? { elements }

    /// O segmento debaixo de um ponto do ecrã. O VoiceOver pergunta na thread principal.
    override func accessibilityHitTest(_ point: NSPoint) -> Any? {
        let element: PoolSegmentElement? = MainActor.assumeIsolated {
            guard let window else { return nil }
            let local = convert(window.convertPoint(fromScreen: point), from: nil)
            return elements.first { frame(ofSegment: $0.segment).contains(local) }
        }
        return element ?? self
    }

    /// O lugar de um segmento, na vista: os segmentos têm largura igual.
    fileprivate func frame(ofSegment segment: Int) -> NSRect {
        let count = control.segmentCount
        guard count > 0 else { return .zero }
        let width = bounds.width / CGFloat(count)
        let fromLeft = Self.segment(at: segment, among: count)
        return NSRect(x: CGFloat(fromLeft) * width, y: bounds.minY, width: width, height: bounds.height)
    }

    /// Escolhe um segmento como o clique o escolhe.
    fileprivate func choose(segment: Int) {
        control.selectedSegment = segment
        control.sendAction(control.action, to: control.target)
        NSAccessibility.post(element: self, notification: .valueChanged)
    }
}

/// Um segmento, para o VoiceOver: um botão de opção com o nome do pool e o do
/// símbolo, que diz se está escolhido e se escolhe ao carregar. Só guarda o
/// segmento e uma referência fraca à vista, e só a usa na thread principal.
private final class PoolSegmentElement: NSAccessibilityElement, @unchecked Sendable {
    private weak var view: PoolSegmentsView?
    let segment: Int

    @MainActor
    init(view: PoolSegmentsView, segment: Int) {
        self.view = view
        self.segment = segment
        super.init()
        setAccessibilityParent(view)
        setAccessibilityRole(.radioButton)
    }

    // O VoiceOver pergunta e carrega na thread principal.
    override func accessibilityFrameInParentSpace() -> NSRect {
        guard let view else { return .zero }
        let segment = segment
        return MainActor.assumeIsolated { view.frame(ofSegment: segment) }
    }

    override func accessibilityValue() -> Any? {
        guard let view else { return nil }
        let segment = segment
        return MainActor.assumeIsolated { NSNumber(value: view.control.selectedSegment == segment) }
    }

    override func accessibilityPerformPress() -> Bool {
        guard let view else { return false }
        let segment = segment
        MainActor.assumeIsolated { view.choose(segment: segment) }
        return true
    }
}

extension Symbol {
    /// O símbolo para um segmento do controlo do sistema, na medida e no peso da
    /// tabela «Medidas» e na cor do seu papel. O controlo desenha uma imagem
    /// modelo na cor do texto: esta não é modelo, e pinta-se no aspeto, claro ou
    /// escuro, de quem a desenha. O VoiceOver não a lê: lê o separador inteiro
    /// (`PoolSegmentsView`).
    fileprivate var segmentImage: NSImage? {
        let configuration = NSImage.SymbolConfiguration(
            pointSize: Measure.SymbolSize.pointSize, weight: Measure.SymbolSize.weight.appKit,
            scale: Measure.SymbolSize.scale.appKit)
        guard
            let symbol = NSImage(systemSymbolName: rawValue, accessibilityDescription: nil)?
                .withSymbolConfiguration(configuration)
        else { return nil }
        let color = NSColor(colorRole.color)
        let image = NSImage(size: symbol.size, flipped: false) { rect in
            symbol.draw(in: rect)
            color.set()
            rect.fill(using: .sourceAtop)
            return true
        }
        image.isTemplate = false
        // Pinta-se de novo a cada desenho: a cor acompanha o modo claro ou escuro.
        image.cacheMode = .never
        return image
    }
}

extension Font.Weight {
    /// O mesmo peso, no AppKit.
    fileprivate var appKit: NSFont.Weight {
        let weights: [(Font.Weight, NSFont.Weight)] = [
            (.ultraLight, .ultraLight), (.thin, .thin), (.light, .light), (.regular, .regular),
            (.medium, .medium), (.semibold, .semibold), (.bold, .bold), (.heavy, .heavy), (.black, .black),
        ]
        return weights.first { $0.0 == self }?.1 ?? .regular
    }
}

extension Image.Scale {
    /// A mesma escala, no AppKit.
    fileprivate var appKit: NSImage.SymbolScale {
        switch self {
        case .small: .small
        case .large: .large
        default: .medium
        }
    }
}
