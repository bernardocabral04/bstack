import AppKit
import CPAQuotasKit
import Observation
import SwiftUI

/// Quem aloja o painel e o ícone na barra de menus: um `MenuBarExtra` em estilo
/// `.window`. É o único ficheiro que o nomeia. O painel e o desenho do ícone
/// vivem na biblioteca e não sabem quem os aloja, por isso trocar o invólucro
/// para `NSStatusItem` só mexe aqui.
struct MenuBarHost: Scene {
    let store: StateStore?
    let isSampleData: Bool
    let clock: ViewClock
    /// O que os comandos do menu de comandos fazem.
    let commands: QueryCommands
    /// O que o menu da conta das linhas do painel faz; `nil` quando não há menu.
    let accountActions: AccountActions?
    /// O separador escolhido, em que o painel abre.
    let poolTab: ChosenPoolTab

    var body: some Scene {
        MenuBarExtra {
            HostedPanel(store: store, isSampleData: isSampleData, clock: clock, commands: commands, poolTab: poolTab)
                .environment(\.accountActions, accountActions)
        } label: {
            HostedLabel(store: store, isSampleData: isSampleData, clock: clock)
        }
        .menuBarExtraStyle(.window)
    }
}

/// O rótulo do item. Pede o nível de cada pool às regras, à hora do relógio das
/// vistas: o ícone redesenha-se quando um nível muda, e apaga-se quando a última
/// consulta bem-sucedida deixa de ser atual.
private struct HostedLabel: View {
    let store: StateStore?
    let isSampleData: Bool
    let clock: ViewClock

    var body: some View {
        MenuBarLabel(levels: store?.state.levels(at: clock.now) ?? [:], isSampleData: isSampleData)
            // Uma consulta que acaba mostra-se à hora em que acabou.
            .onChange(of: store?.state.lastAttempt) { clock.tick() }
    }
}

/// O painel dentro do invólucro. Os sinais de que o painel abriu e fechou são do
/// invólucro e não do painel: a abertura pede uma consulta à loja.
private struct HostedPanel: View {
    let store: StateStore?
    let isSampleData: Bool
    let clock: ViewClock
    let commands: QueryCommands
    @Bindable var poolTab: ChosenPoolTab

    /// Do topo do painel ao fundo da área útil do ecrã onde ele abre. Antes de a
    /// janela dizer onde está, conta com a área útil do ecrã principal.
    @State private var roomBelowTop = PanelRoom.belowMenuBar(of: NSScreen.main)

    var body: some View {
        QuotaPanel(
            state: store?.state ?? RefreshState(),
            chosenPool: $poolTab.pool,
            requestsHeldUntil: store?.requestsHeldUntil,
            isRefreshing: store?.isRefreshing ?? false,
            now: clock.now,
            isSampleData: isSampleData,
            roomBelowTop: roomBelowTop,
            onRefresh: store.map { store in { @MainActor in _ = store.refreshNow() } }
        ) {
            CommandMenu(commands: commands)
        }
        // O macOS não trava a altura desta janela (facto 6): é o painel que se
        // limita, pelo sítio onde a janela está.
        .background(PanelRoomReader { roomBelowTop = $0 })
        // O sinal de abertura que o esqueleto provou: dispara uma vez por abertura.
        .onAppear {
            clock.panelDidOpen()
            store?.panelDidOpen()
        }
        .onDisappear { clock.panelDidClose() }
    }
}

/// O espaço que o painel tem para crescer: do seu topo ao fundo da área útil do
/// ecrã, que desconta a Dock quando está visível. Quanto fica livre no fundo é
/// do contrato de aspeto, e é o painel que o desconta.
@MainActor
private enum PanelRoom {
    /// O espaço por baixo da barra de menus de um ecrã: o painel abre logo aí.
    static func belowMenuBar(of screen: NSScreen?) -> CGFloat? {
        screen?.visibleFrame.height
    }

    /// O espaço por baixo do topo da janela do painel, no ecrã onde ela está.
    /// Uma janela que ainda não foi posta no seu sítio não diz nada: conta a
    /// área útil do ecrã.
    static func below(_ window: NSWindow) -> CGFloat? {
        guard let screen = window.screen ?? NSScreen.main else { return nil }
        let usable = screen.visibleFrame
        let top = window.frame.maxY
        guard window.isVisible, top > usable.minY, top <= screen.frame.maxY else {
            return belowMenuBar(of: screen)
        }
        return top - usable.minY
    }
}

/// Lê a janela que aloja o painel e diz o espaço que ela tem para crescer, ao
/// entrar na janela e sempre que ela muda de sítio, de tamanho ou de ecrã.
private struct PanelRoomReader: NSViewRepresentable {
    let onChange: @MainActor (CGFloat?) -> Void

    func makeNSView(context: Context) -> WindowWatcher {
        WindowWatcher(onChange: onChange)
    }

    func updateNSView(_ watcher: WindowWatcher, context: Context) {
        watcher.onChange = onChange
    }

    final class WindowWatcher: NSView {
        var onChange: @MainActor (CGFloat?) -> Void
        private var observers: [any NSObjectProtocol] = []

        init(onChange: @escaping @MainActor (CGFloat?) -> Void) {
            self.onChange = onChange
            super.init(frame: .zero)
        }

        @available(*, unavailable)
        required init?(coder: NSCoder) {
            fatalError("o painel não se lê de um ficheiro")
        }

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            stopObserving()
            guard let window else { return }
            let center = NotificationCenter.default
            let signals: [(Notification.Name, AnyObject?)] = [
                (NSWindow.didMoveNotification, window),
                (NSWindow.didResizeNotification, window),
                (NSWindow.didChangeScreenNotification, window),
                (NSWindow.didBecomeKeyNotification, window),
                (NSApplication.didChangeScreenParametersNotification, nil),
            ]
            observers = signals.map { name, object in
                center.addObserver(forName: name, object: object, queue: .main) { [weak self] _ in
                    MainActor.assumeIsolated { self?.report() }
                }
            }
            // Na volta seguinte: a vista entra na janela a meio de uma atualização.
            Task { @MainActor [weak self] in self?.report() }
        }

        private func report() {
            guard let window else { return }
            onChange(PanelRoom.below(window))
        }

        private func stopObserving() {
            for observer in observers { NotificationCenter.default.removeObserver(observer) }
            observers = []
        }
    }
}

/// O relógio das vistas: a hora a que o ícone e o painel se mostram. As vistas
/// desenham o que as regras devolvem a essa hora, e por isso o que muda só com o
/// passar do tempo (o símbolo de atualizar que volta a acender, «sem dados
/// atuais», uma medição que envelhece) aparece quando este relógio anda.
@MainActor
@Observable
final class ViewClock {
    private(set) var now: Date

    /// O passo com o painel aberto, em segundos: o símbolo de atualizar volta a
    /// acender no segundo em que os 10 s acabam.
    private static let openStep: TimeInterval = 1
    /// O passo com o painel fechado: só o ícone se vê, e muda ao minuto.
    private static let closedStep: TimeInterval = 60

    @ObservationIgnored private let clock: any StoreClock
    @ObservationIgnored private var ticking: Task<Void, Never>?

    init(clock: any StoreClock) {
        self.clock = clock
        now = clock.now
        tick(every: Self.closedStep)
    }

    func panelDidOpen() {
        tick(every: Self.openStep)
    }

    func panelDidClose() {
        tick(every: Self.closedStep)
    }

    /// Acerta a hora já, sem esperar pelo passo seguinte.
    func tick() {
        now = clock.now
    }

    private func tick(every step: TimeInterval) {
        ticking?.cancel()
        tick()
        ticking = Task { [weak self, clock] in
            while true {
                do { try await clock.sleep(for: step) } catch { return }
                guard let self else { return }
                self.tick()
            }
        }
    }
}
