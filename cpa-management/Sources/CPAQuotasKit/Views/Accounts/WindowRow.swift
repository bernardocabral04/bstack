import SwiftUI

/// A linha de uma janela: o nome, a barra de quota, o símbolo num lugar fixo, a
/// percentagem alinhada à direita e a reposição ou a idade. As colunas têm
/// largura fixa, para as percentagens de todas as linhas ficarem na mesma coluna
/// e nada mudar de sítio quando os valores mudam.
///
/// Desenha o que as regras dizem da janela: o nível vem delas, e sem nível não
/// há cor do semáforo nem símbolo de nível. Uma medição antiga fica a cinzento,
/// com o relógio e a idade, ou «clock mismatch» quando vem do futuro. Numa
/// janela reposta sem leitura, «Reset … · no new reading» ocupa o lugar da
/// barra, do número e da reposição.
struct WindowRow: View {
    /// O que a linha mostra da janela.
    enum Kind {
        /// A medição de uma conta que pode servir.
        case reading
        /// Uma das últimas medições de uma conta que não pode servir: a barra
        /// cinzenta, o número em texto secundário e a idade, sem cor nem símbolo,
        /// seja qual for o número.
        case lastReading
    }

    let window: ShownWindow
    let kind: Kind
    /// A hora a que o painel se mostra.
    let now: Date
    /// O lugar da linha na cascata de abertura; `nil` nas últimas medições, que
    /// aparecem já com o seu valor.
    let cascade: CascadeLine?

    @Environment(\.locale) private var locale
    @Environment(\.timeZone) private var timeZone

    var body: some View {
        Group {
            switch look {
            case .resetWithoutReading:
                row {
                    // Diz um estado: vai em texto principal, como «No reading».
                    ValueText(
                        label: WindowWording.resetWithoutReading(window.window.reset, at: now, in: region), role: .detail
                    )
                    .foregroundStyle(ColorRole.primaryText.color)
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
            case .level(_, let percent), .notCurrent(let percent, _, _):
                // Uma só linha para os dois casos: quando uma medição envelhece,
                // a barra muda de cor no sítio e não volta a encher do zero.
                AnimatedQuota(value: percent, cascade: cascade) { moving in
                    row { numbered(percent: percent, moving: moving) }
                }
            }
        }
        .highlightsChange(of: shownByRefresh)
        .accessibilityElement(children: .combine)
    }

    /// A linha: o nome da janela e, a seguir, o que ela mostra.
    private func row(@ViewBuilder _ shown: () -> some View) -> some View {
        HStack(spacing: Measure.WindowRow.columnSpacing) {
            Text(window.label)
                .font(TypeRole.detail.font)
                .foregroundStyle(ColorRole.secondaryText.color)
                .frame(width: Measure.WindowRow.nameWidth, alignment: .leading)
            shown()
        }
        .lineLimit(1)
        .indentedUnderAccount()
        .frame(height: Measure.rowHeight)
    }

    /// O que a linha mostra da consulta: o número da medição tal como se escreve
    /// e a forma como se desenha (o nível, uma medição antiga, uma reposta sem
    /// leitura). O que muda só com o relógio não acende: o realce pede também
    /// uma consulta nova.
    private var shownByRefresh: ShownByRefresh {
        ShownByRefresh(
            number: CompactNumber.percent(window.window.reading.remainingPercent), look: look.withoutNumber)
    }

    private struct ShownByRefresh: Equatable {
        let number: String
        let look: WindowLook
    }

    /// O que uma janela com número mostra depois do nome, pelo que as regras
    /// dizem da sua medição.
    @ViewBuilder private func numbered(percent: Double, moving: MovingQuota) -> some View {
        switch look {
        case .resetWithoutReading:
            EmptyView()
        case .level(let level, _):
            columns(
                percent: percent, moving: moving, barColor: Self.barColor(of: level),
                // O símbolo de nível é o único que diz o nível: lê-se.
                symbol: Self.symbol(of: level)?.spokenImage,
                percentageRole: Self.percentageRole(of: level), percentageColor: .primaryText
            ) {
                // A outra forma da reposição aparece ao deixar o cursor sobre o texto.
                let reset = WindowWording.reset(window.window.reset, at: now, in: region)
                ValueText(label: reset.shown, role: .detail)
                    .help(reset.other.text)
            }
        case .notCurrent(_, let mark, let note):
            columns(
                percent: percent, moving: moving, barColor: .oldReading,
                // A idade, escrita ao lado, já diz que a medição é antiga.
                symbol: mark?.silentImage,
                percentageRole: .windowPercentageOld, percentageColor: .secondaryText
            ) {
                switch note {
                case .age: ValueText(label: WindowWording.age(of: window.window.reading, at: now), role: .detail)
                case .clockMismatch: Text(WindowWording.clockMismatch)
                }
            }
        }
    }

    private var look: WindowLook { WindowLook(window, kind: kind) }

    private var region: RegionSettings { RegionSettings(locale: locale, timeZone: timeZone) }

    /// As colunas de uma janela com número, depois do nome: a barra no que
    /// sobra, o símbolo, a percentagem e a reposição ou a idade. Cada coluna é um
    /// contentor: vazia, continua a ocupar o seu lugar, e por isso a barra a
    /// encher e o número a contar não deslocam nada.
    @ViewBuilder private func columns(
        percent: Double, moving: MovingQuota, barColor: ColorRole, symbol: (some View)?,
        percentageRole: TypeRole, percentageColor: ColorRole, @ViewBuilder note: () -> some View
    ) -> some View {
        QuotaBar(remainingPercent: moving.bar, colorRole: barColor)
            .frame(maxWidth: .infinity)
        ZStack {
            // A cor é a do símbolo, nunca a de um número.
            symbol
        }
        .frame(width: Measure.WindowRow.levelSymbolWidth)
        CountingNumber(moving.number) { Text(CompactNumber.percent($0)) }
            .font(percentageRole.font)
            .foregroundStyle(percentageColor.color)
            .frame(width: Measure.WindowRow.percentageWidth, alignment: .trailing)
            // Lê-se o número da medição, e não um por onde a contagem passa.
            .accessibilityLabel(CompactNumber.percent(percent))
        ZStack { note() }
            .font(TypeRole.detail.font)
            .foregroundStyle(ColorRole.secondaryText.color)
            .frame(width: Measure.WindowRow.resetWidth, alignment: .leading)
    }

    private static func barColor(of level: QuotaLevel) -> ColorRole {
        switch level {
        case .normal: .headroom
        case .attention: .attention
        case .critical: .critical
        }
    }

    /// O número leva peso, nunca cor: seminegrito em atenção e em crítico.
    private static func percentageRole(of level: QuotaLevel) -> TypeRole {
        switch level {
        case .normal: .windowPercentage
        case .attention, .critical: .windowPercentageMarked
        }
    }

    private static func symbol(of level: QuotaLevel) -> Symbol? {
        switch level {
        case .normal: nil
        case .attention: .attentionLevel
        case .critical: .criticalLevel
        }
    }
}
