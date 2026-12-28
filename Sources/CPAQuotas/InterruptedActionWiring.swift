import AppKit
import CPAQuotasKit

/// A ação interrompida, montada no ponto de entrada: ao arrancar, o condutor
/// confere o registo de alterações e, com uma intenção sem desfecho, a janela da
/// ação abre por si.
///
/// Só a app que lê os pools reais e o ensaio (`--rehearsal`) têm condutor; no
/// ensaio, o registo é o da pasta do ensaio. Com dados fictícios nada disto se
/// cria: o registo não se lê e a janela não abre.
@MainActor
enum InterruptedActionWiring {
    /// Confere o registo logo que a app acaba de arrancar: a janela da ação
    /// precisa da aplicação a correr para aparecer. Se a app já estiver a correr,
    /// confere já. Conferir duas vezes não abre duas: com uma ação aberta, o
    /// condutor não abre outra.
    static func openOnLaunch(_ driver: ActionDriver) {
        _ = NotificationCenter.default.addObserver(
            forName: NSApplication.didFinishLaunchingNotification, object: nil, queue: .main
        ) { _ in
            MainActor.assumeIsolated { _ = driver.openInterruptedAction() }
        }
        Task { @MainActor in
            if NSApplication.shared.isRunning { driver.openInterruptedAction() }
        }
    }
}
