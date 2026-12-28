import SwiftUI

/// A linha de um provider num pool: o nome e, à direita, o total do pool. O total
/// é só texto, sem barra, tal como as regras o escrevem; leva o símbolo de nível
/// quando está em atenção ou crítico e o relógio quando tem uma medição antiga.
///
/// Ao abrir o painel a soma conta do zero, e do valor antigo ao novo quando uma
/// consulta a muda. Enquanto conta, o texto guarda o lugar do mais largo por
/// onde passa: os símbolos não saem do sítio.
struct ProviderTotalRow: View {
    let provider: Provider
    let total: PoolTotal
    /// O lugar da linha na cascata de abertura.
    let cascade: CascadeLine

    var body: some View {
        HStack(spacing: Measure.Spacing.pt6) {
            Text(provider.name)
                .font(TypeRole.poolOrProviderName.font)
                .foregroundStyle(ColorRole.secondaryText.color)
            Spacer(minLength: 0)
            HStack(spacing: Measure.Spacing.pt4) {
                // Aqui os símbolos dizem sozinhos o nível e a medição antiga: leem-se.
                ForEach(symbols, id: \.self) { symbol in
                    symbol.spokenImage
                }
                totalNumber
                    .foregroundStyle(ColorRole.primaryText.color)
            }
        }
        .lineLimit(1)
        .padding(.horizontal, Measure.panelSideMargin)
        .frame(height: Measure.rowHeight)
        .highlightsChange(of: ShownByRefresh(text: total.text, symbols: symbols))
        .accessibilityElement(children: .combine)
    }

    /// O que a linha mostra da consulta.
    private struct ShownByRefresh: Equatable {
        let text: String
        let symbols: [Symbol]
    }

    /// O total: uma soma conta até ao seu valor; os outros são só o seu texto.
    @ViewBuilder private var totalNumber: some View {
        if case .sum(let sum) = total {
            AnimatedQuota(value: sum.remainingPercent, cascade: cascade) { moving in
                ZStack(alignment: .trailing) {
                    // O lugar do texto mais largo por onde a contagem passa: o da
                    // partida ou o da chegada.
                    Text(Self.styled(total.text)).hidden()
                    if moving.origin != sum.remainingPercent {
                        Text(Self.styled(Self.text(of: sum, passingThrough: moving.origin))).hidden()
                    }
                    CountingNumber(moving.number) { passing in
                        Text(Self.styled(Self.text(of: sum, passingThrough: passing)))
                    }
                }
                // Lê-se o total da consulta, e não um por onde a contagem passa.
                .accessibilityElement(children: .ignore)
                .accessibilityLabel(total.text)
            }
        } else {
            Text(Self.styled(total.text))
        }
    }

    /// O texto de uma soma num valor por onde a contagem passa, escrito pelas
    /// regras. A caminho, o valor vai por inteiros: o que só o valor da consulta
    /// pode dizer, como «<1%», não aparece a meio, e assim o texto nunca é mais
    /// largo do que o da partida ou o da chegada.
    private static func text(of sum: PoolTotal.Sum, passingThrough passing: Double) -> String {
        let remaining = passing == sum.remainingPercent ? passing : passing.rounded()
        return PoolTotal.sum(
            PoolTotal.Sum(
                remainingPercent: remaining, maximumPercent: sum.maximumPercent, isAtLeast: sum.isAtLeast,
                containsOldReading: sum.containsOldReading)
        ).text
    }

    /// Os símbolos do total, pelo que as regras dizem dele: o símbolo de nível e,
    /// depois, o relógio. Um total «at least» e um «No reading» não levam nenhum
    /// símbolo de nível.
    private var symbols: [Symbol] {
        switch total {
        case .noAccountCanServe:
            return [.criticalLevel]
        case .noReading:
            return []
        case .sum(let sum):
            var symbols: [Symbol] = []
            switch sum.level {
            case .attention: symbols.append(.attentionLevel)
            case .critical: symbols.append(.criticalLevel)
            case .normal, nil: break
            }
            if sum.containsOldReading { symbols.append(.oldReading) }
            return symbols
        }
    }

    /// O texto do total com as percentagens na letra dos valores.
    private static func styled(_ words: String) -> AttributedString {
        var text = AttributedString(words)
        text.font = TypeRole.poolTotal.font
        for match in words.matches(of: /<?[0-9]+%/) {
            guard let range = Range(match.range, in: text) else { continue }
            text[range].font = TypeRole.poolTotal.valueFont
        }
        return text
    }
}
