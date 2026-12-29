import Observation

/// O que o painel sabe dos avisos da app: se estão desligados, e como abrir as
/// Definições › Notificações. Quem monta a app mantém-no pelo que o macOS diz
/// da autorização; o rodapé recebe-o pelo ambiente e só o mostra.
@MainActor
@Observable
public final class NotificationsStatus {
    /// Os avisos estão recusados ou desligados nas Definições.
    public var isOff: Bool

    @ObservationIgnored private let onOpenSettings: @MainActor () -> Void

    /// - Parameter openSettings: abre as Definições › Notificações. A linha do
    ///   rodapé não é um interruptor: o único é o do sistema.
    public init(isOff: Bool = false, openSettings: @escaping @MainActor () -> Void) {
        self.isOff = isOff
        onOpenSettings = openSettings
    }

    func openSettings() {
        onOpenSettings()
    }
}
