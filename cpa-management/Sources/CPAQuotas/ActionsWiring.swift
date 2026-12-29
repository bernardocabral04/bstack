import AppKit
import CPAQuotasKit
import SwiftUI

/// As ações com efeito, montadas no ponto de entrada: o condutor sobre a loja de
/// estado e o seu leitor, o registo de alterações na pasta da app e a
/// janela da ação. Os adaptadores reais só se criam aqui.
///
/// Sem argumentos, e no ensaio, o menu da conta oferece os comandos que algum
/// lugar de ação conduz, e uma ação interrompida abre a janela ao arrancar; no
/// ensaio, o registo de alterações fica na pasta do ensaio. Com `--fixture` as
/// ações ficam desligadas: os comandos aparecem apagados, com «Unavailable with
/// sample data», e nada se cria, se lê nem se escreve em disco. Sem loja não há
/// menu da conta.
@MainActor
struct ActionsWiring {
    /// O que o menu da conta das linhas do painel faz. `nil` quando não há menu.
    let accountActions: AccountActions?

    /// - Parameters:
    ///   - reader: o leitor da loja, sobre os adaptadores reais ou os do ensaio.
    ///     As ações escrevem por ele, para um pool que rejeitou a chave não
    ///     receber mais nenhum pedido. `nil` com `--fixture`.
    ///   - actionsRun: as ações correm; com `--fixture` ficam desligadas.
    ///   - folder: a pasta da app, onde fica o registo de alterações; no ensaio,
    ///     a pasta do ensaio.
    ///   - listener: quem escuta o retorno do início de sessão; `nil` enquanto
    ///     nenhuma ação o usa.
    ///   - slots: os lugares das três ações.
    init(
        store: StateStore?,
        reader: ManagementReader?,
        actionsRun: Bool,
        folder: AppFolder,
        clock: any StoreClock,
        listener: (any LoopbackListener)? = nil,
        slots: ActionSlots = ActionSlots()
    ) {
        guard let store else {
            accountActions = nil
            return
        }
        if !actionsRun {
            accountActions = AccountActions(
                offer: { account in AccountMenuOffer(store.state.commands(for: account), mode: .sampleData) },
                // Com dados fictícios nenhum comando está disponível: não há gesto a seguir.
                start: { _, _ in })
            return
        }
        guard let reader else {
            accountActions = nil
            return
        }
        let driver = ActionDriver(
            store: store,
            seams: ActionSeams(
                reader: reader, clock: clock, changeLog: ChangeLogFile(folder: folder.url), listener: listener),
            slots: slots)
        let window = ActionWindowHost(driver: driver)
        driver.onStart = { window.show() }
        driver.onClose = { window.hide() }
        // Uma ação que ficou a meio da última vez abre a janela por si.
        InterruptedActionWiring.openOnLaunch(driver)
        accountActions = AccountActions(
            offer: { account in
                AccountMenuOffer(store.state.commands(for: account), mode: .live(offered: driver.commands))
            },
            start: { command, account in
                // Com uma ação já aberta não começa outra: a janela dela vem para a frente.
                if !driver.start(command, on: account) { window.show() }
            })
    }
}

/// Quem aloja a janela da ação: uma janela própria, sem botão de fechar, que só
/// existe enquanto há uma ação. Fecha quando o condutor diz que a ação acabou, e
/// isso só acontece por um gesto.
///
/// Cada fase que espera um gesto traz a janela para a frente. Com a app à
/// frente, a janela fica com o teclado (é a key window): o botão predefinido
/// aparece como tal e o Enter carrega nele. Com outra app à frente, como o
/// browser no fim do início de sessão, a janela vem para a frente sem lhe tirar
/// o teclado: um Enter escrito noutra app nunca decide nada que o utilizador não
/// viu (ADR 0012, «Nenhum é automático»). Um clique na janela dá-lhe o teclado.
@MainActor
private final class ActionWindowHost {
    private let driver: ActionDriver
    private var panel: NSPanel?

    init(driver: ActionDriver) {
        self.driver = driver
        followPhases()
    }

    /// Segue as fases do condutor enquanto a app corre.
    private func followPhases() {
        withObservationTracking {
            _ = driver.phase
        } onChange: { [weak self] in
            // Avisa antes da mudança: a fase nova lê-se depois dela.
            Task { @MainActor in
                self?.phaseChanged()
                self?.followPhases()
            }
        }
    }

    private func phaseChanged() {
        guard let panel, panel.isVisible, let phase = driver.phase, !phase.isRunning else { return }
        if NSApplication.shared.isActive {
            panel.makeKeyAndOrderFront(nil)
        } else {
            panel.orderFrontRegardless()
        }
    }

    func show() {
        let panel = self.panel ?? makePanel()
        self.panel = panel
        if !panel.isVisible { panel.center() }
        // A app não tem ícone na Dock: só vem para a frente quando se pede.
        NSApplication.shared.activate()
        panel.makeKeyAndOrderFront(nil)
    }

    func hide() {
        panel?.orderOut(nil)
        panel = nil
    }

    private func makePanel() -> NSPanel {
        let content = NSHostingController(rootView: ActionWindow(driver: driver))
        // A barra de título fica por cima do conteúdo e não lhe tira espaço: a
        // margem de cima, até ao ícone, é a dos lados.
        content.safeAreaRegions = []
        let panel = NSPanel(contentViewController: content)
        // Só a barra de título, sem botões: a janela não se fecha por fora da ação.
        panel.styleMask = [.titled, .fullSizeContentView]
        panel.titleVisibility = .hidden
        panel.titlebarAppearsTransparent = true
        panel.isMovableByWindowBackground = true
        panel.isReleasedWhenClosed = false
        panel.hidesOnDeactivate = false
        panel.level = .floating
        return panel
    }
}
