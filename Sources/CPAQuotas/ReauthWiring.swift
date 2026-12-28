import CPAQuotasKit

/// Reautenticar, montado no ponto de entrada: quem abre o browser e quem escuta
/// o retorno do início de sessão. São adaptadores reais e só aqui se criam; a
/// escuta só abre a porta durante um início de sessão.
///
/// Só a app que lê os pools reais e o ensaio (`--rehearsal`) os têm. Com dados
/// fictícios as ações não correm e nada disto se cria.
@MainActor
struct ReauthWiring {
    /// Quem escuta o retorno, só em `127.0.0.1`.
    let listener: any LoopbackListener
    /// Os lugares das três ações, com o de reautenticar a abrir o browser do Mac.
    let slots: ActionSlots

    init() {
        listener = LocalLoopbackListener()
        slots = ActionSlots(reauthenticate: ReauthenticateSlot(browser: SystemBrowserOpener()))
    }
}
