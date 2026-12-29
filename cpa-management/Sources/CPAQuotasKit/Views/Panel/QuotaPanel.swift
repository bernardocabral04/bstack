import SwiftUI

/// O painel: a seleção de pools no topo, um pool de cada vez por baixo,
/// tudo aberto, e o rodapé fixo no fundo (ADR 0006, ask 42). Desenha o que as
/// regras devolvem e não sabe quem o aloja.
///
/// A altura acompanha o pool à vista até perto do fundo do ecrã. Só a partir daí
/// o painel desloca, com a faixa do pool presa no topo e o rodapé sempre à vista.
///
/// Sem nunca ter havido uma consulta bem-sucedida, o painel é pequeno: diz «No
/// data» e o motivo por baixo dos separadores, e não mostra pools vazios. Numa
/// consulta falhada fica a última bem-sucedida, e é o rodapé que diz a falha.
public struct QuotaPanel<Commands: View>: View {
    private let content: PanelContent
    @Binding private var chosenPool: Pool
    private let isRefreshing: Bool
    private let now: Date
    private let isSampleData: Bool
    private let roomBelowTop: CGFloat?
    private let onRefresh: (@MainActor () -> Void)?
    private let commands: Commands

    /// A cascata de abertura ainda decorre. Volta a valer a cada abertura.
    @State private var isOpening = true

    /// O painel com o que a loja de estado sabe, tal como se mostra à hora dada.
    /// - Parameters:
    ///   - state: o que a loja sabe.
    ///   - chosenPool: o pool do separador escolhido.
    ///   - requestsHeldUntil: a hora até à qual um pedido não lança uma consulta.
    ///   - isRefreshing: há uma consulta em curso.
    ///   - now: a hora a que o painel se mostra.
    ///   - isSampleData: a app corre com dados fictícios.
    ///   - roomBelowTop: do topo do painel ao fundo da área útil do ecrã onde
    ///     ele abre, em pontos; `nil` quando quem o aloja não o sabe, e o painel
    ///     fica com a altura do conteúdo.
    ///   - onRefresh: pede uma consulta; `nil` quando não há a quem pedir.
    ///   - commands: o que o botão «…» do rodapé abre.
    public init(
        state: RefreshState,
        chosenPool: Binding<Pool>,
        requestsHeldUntil: Date?,
        isRefreshing: Bool,
        now: Date,
        isSampleData: Bool,
        roomBelowTop: CGFloat?,
        onRefresh: (@MainActor () -> Void)?,
        @ViewBuilder commands: () -> Commands
    ) {
        let held = requestsHeldUntil.map { now < $0 } ?? false
        self.init(
            content: PanelContent(state: state, at: now),
            chosenPool: chosenPool,
            isRefreshing: isRefreshing,
            now: now,
            isSampleData: isSampleData,
            roomBelowTop: roomBelowTop,
            onRefresh: held ? nil : onRefresh,
            commands: commands
        )
    }

    init(
        content: PanelContent,
        chosenPool: Binding<Pool>,
        isRefreshing: Bool = false,
        now: Date,
        isSampleData: Bool,
        roomBelowTop: CGFloat? = nil,
        onRefresh: (@MainActor () -> Void)?,
        @ViewBuilder commands: () -> Commands
    ) {
        self.content = content
        _chosenPool = chosenPool
        self.isRefreshing = isRefreshing
        self.now = now
        self.isSampleData = isSampleData
        self.roomBelowTop = roomBelowTop
        self.onRefresh = onRefresh
        self.commands = commands()
    }

    public var body: some View {
        VStack(spacing: 0) {
            PoolTabBar(tabs: content.tabs, chosen: $chosenPool)
            // O que desloca quando não cabe: o pool escolhido, sem os separadores
            // nem o rodapé.
            ScrollView {
                VStack(spacing: 0) {
                    if content.hasNoData {
                        NoDataMessage(failedRefresh: content.failureUnderNoData)
                    }
                    if let pool = content.shown(chosenPool) {
                        PoolSection(pool: pool, now: now, cascade: CascadeLine.starts(of: [pool])[0])
                    }
                }
            }
            // Outro separador abre no topo do seu pool.
            .id(chosenPool)
            // Enquanto couber, o painel não desloca nem ressalta.
            .scrollBounceBehavior(.basedOnSize)
            .environment(\.panelIsOpening, isOpening)
            // As linhas só acendem com o que uma consulta nova traz.
            .environment(
                \.refreshStamp, RefreshStamp(updatedAt: content.updatedAt, failedAt: content.failedRefresh?.at))
            PanelFooter(
                updatedAt: content.updatedAt,
                failedRefresh: content.failureInFooter,
                isRefreshing: isRefreshing,
                isSampleData: isSampleData,
                onRefresh: onRefresh
            ) {
                commands
            }
        }
        .frame(width: Measure.panelWidth)
        // A altura é a do conteúdo até ao limite; daí para cima, é o limite.
        .frame(maxHeight: maximumHeight)
        .fixedSize(horizontal: false, vertical: true)
        // Passada a abertura, uma linha que apareça já vem com o seu valor.
        .task {
            do {
                try await Task.sleep(for: .seconds(Motion.PanelOpening.whole))
                isOpening = false
            } catch {
                // O painel fechou a meio da abertura.
            }
        }
        .onDisappear { isOpening = true }
    }

    /// A altura máxima do painel: até `Measure.panelBottomGap` do fundo do ecrã.
    private var maximumHeight: CGFloat? {
        roomBelowTop.map { max($0 - Measure.panelBottomGap, 0) }
    }
}

// MARK: - Previews

/// Dados fictícios para os previews: nenhum vem de um pool.
private enum PreviewData {
    /// 16 de dezembro de 2026, 17:58 UTC.
    static let updatedAt = Date(timeIntervalSince1970: 1_797_443_880)

    /// Um ecrã onde o painel não cabe: o conteúdo desloca.
    static let shortScreenRoom: CGFloat = 160

    static func sum(_ remaining: Double, of maximum: Double, atLeast: Bool = false, old: Bool = false) -> PoolTotal {
        .sum(
            PoolTotal.Sum(
                remainingPercent: remaining, maximumPercent: maximum, isAtLeast: atLeast, containsOldReading: old))
    }

    static func pool(_ pool: Pool, _ level: PoolLevel, claude: PoolTotal, codex: PoolTotal) -> ShownPool {
        ShownPool(
            pool: pool, status: .read, level: level, lastReadAt: updatedAt,
            providers: [
                ShownProvider(provider: .claude, total: claude, accounts: []),
                ShownProvider(provider: .codex, total: codex, accounts: []),
            ])
    }

    static let normal = [
        pool(.personal, .normal, claude: sum(106, of: 200), codex: sum(37, of: 100)),
        pool(.work, .normal, claude: sum(133, of: 200), codex: sum(135, of: 200)),
        pool(.studio, .normal, claude: sum(88, of: 100), codex: sum(91, of: 100)),
    ]

    /// O Personal sem nada a assinalar, e um problema em cada um dos outros
    /// separadores: o Work crítico e o Studio em atenção.
    static let attentionElsewhere = [
        pool(.personal, .normal, claude: sum(106, of: 200), codex: sum(37, of: 100)),
        pool(.work, .critical, claude: sum(4, of: 100), codex: sum(135, of: 200)),
        pool(.studio, .attention, claude: sum(18, of: 100), codex: sum(91, of: 100)),
    ]

    /// Todas as formas que o total do pool toma.
    static let totalForms = [
        pool(.personal, .attention, claude: sum(18, of: 200), codex: sum(4, of: 200, atLeast: true)),
        pool(.work, .critical, claude: sum(4, of: 100), codex: .noAccountCanServe),
        pool(.studio, .normal, claude: sum(106, of: 200, old: true), codex: .noReading),
    ]
}

#Preview("Normal") {
    @Previewable @State var chosen = Pool.personal
    QuotaPanel(
        content: PanelContent(pools: PreviewData.normal, updatedAt: PreviewData.updatedAt), chosenPool: $chosen,
        now: PreviewData.updatedAt, isSampleData: false, onRefresh: {}
    ) {
        Button("Quit CPA Quotas") {}
    }
}

#Preview("Tabs · a pool in another tab needs attention") {
    @Previewable @State var chosen = Pool.personal
    QuotaPanel(
        content: PanelContent(pools: PreviewData.attentionElsewhere, updatedAt: PreviewData.updatedAt),
        chosenPool: $chosen, now: PreviewData.updatedAt, isSampleData: false, onRefresh: {}
    ) {
        Button("Quit CPA Quotas") {}
    }
}

#Preview("Normal · sample data, refresh held") {
    @Previewable @State var chosen = Pool.work
    QuotaPanel(
        content: PanelContent(pools: PreviewData.normal, updatedAt: PreviewData.updatedAt), chosenPool: $chosen,
        now: PreviewData.updatedAt, isSampleData: true, onRefresh: nil
    ) {
        Button("Quit CPA Quotas") {}
    }
}

#Preview("Pool total forms") {
    @Previewable @State var chosen = Pool.personal
    QuotaPanel(
        content: PanelContent(pools: PreviewData.totalForms, updatedAt: PreviewData.updatedAt), chosenPool: $chosen,
        now: PreviewData.updatedAt, isSampleData: false, onRefresh: {}
    ) {
        Button("Quit CPA Quotas") {}
    }
}

#Preview("Scrolling · pool band pinned, footer in view") {
    @Previewable @State var chosen = Pool.work
    QuotaPanel(
        content: PanelContent(pools: PreviewData.totalForms, updatedAt: PreviewData.updatedAt), chosenPool: $chosen,
        now: PreviewData.updatedAt, isSampleData: false, roomBelowTop: PreviewData.shortScreenRoom, onRefresh: {}
    ) {
        Button("Quit CPA Quotas") {}
    }
}

#Preview("Refreshing") {
    @Previewable @State var chosen = Pool.personal
    QuotaPanel(
        content: PanelContent(pools: PreviewData.normal, updatedAt: PreviewData.updatedAt), chosenPool: $chosen,
        isRefreshing: true, now: PreviewData.updatedAt, isSampleData: false, onRefresh: {}
    ) {
        Button("Quit CPA Quotas") {}
    }
}
