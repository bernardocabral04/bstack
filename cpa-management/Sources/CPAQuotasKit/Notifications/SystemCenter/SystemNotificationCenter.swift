import UserNotifications

/// O que o adaptador das notificações fez, ou o que o macOS lhe disse. Serve o
/// registo da app: nenhum caso leva um endereço nem uma percentagem.
public enum SystemNotificationEvent: Hashable, Sendable {
    /// Um aviso foi entregue ao macOS.
    case handedOver
    /// O macOS recusou um aviso, como faz sem autorização.
    case refused
    /// A app pediu a retirada destes avisos.
    case withdrawn(count: Int)
    /// O macOS perguntou como apresentar o aviso, com a app em primeiro plano.
    case willPresent
    /// O clique num aviso: o adaptador já o retirou.
    case clicked
}

/// O adaptador real das notificações: entrega e retira os avisos da app pelo
/// `UNUserNotificationCenter`, ao nível `.active`, sem botões e sem agrupamento.
/// Com um Focus ligado o macOS entrega-os em silêncio no Notification Center.
///
/// O `UNUserNotificationCenter` termina o processo fora de um bundle. Por isso
/// este adaptador só é criado no ponto de entrada e fica fora do caminho de
/// `swift test`.
public final class SystemNotificationCenter: NSObject, UNUserNotificationCenterDelegate, NotificationDelivery {
    private let onEvent: @Sendable (SystemNotificationEvent) -> Void

    private var center: UNUserNotificationCenter { .current() }

    /// Cria o adaptador e fica como delegado do centro de notificações. Tem de
    /// ser criado antes de o arranque da app acabar: o delegado é quem apresenta
    /// um aviso com a app em primeiro plano e quem recebe o clique.
    public init(onEvent: @escaping @Sendable (SystemNotificationEvent) -> Void = { _ in }) {
        self.onEvent = onEvent
        super.init()
        center.delegate = self
    }

    public func authorization() async -> NotificationAuthorization {
        switch await center.notificationSettings().authorizationStatus {
        case .notDetermined: .notDetermined
        case .denied: .denied
        default: .authorized
        }
    }

    /// Pede a autorização. O macOS só mostra o pedido uma vez; depois responde
    /// logo com o que ficou decidido. Um pedido que falha fica por autorizar.
    public func requestAuthorization() async -> Bool {
        (try? await center.requestAuthorization(options: [.alert, .sound])) ?? false
    }

    public func deliver(_ notification: AppNotification) async throws {
        let content = UNMutableNotificationContent()
        content.title = notification.title
        content.body = notification.body
        if let subtitle = notification.subtitle { content.subtitle = subtitle }
        if notification.playsDefaultSound { content.sound = .default }
        content.interruptionLevel = .active
        do {
            // Sem gatilho, o aviso é entregue já.
            try await center.add(
                UNNotificationRequest(identifier: notification.identifier, content: content, trigger: nil))
            onEvent(.handedOver)
        } catch {
            onEvent(.refused)
            throw error
        }
    }

    /// Retira os avisos do Notification Center. Ignora os que já lá não estão.
    public func withdraw(identifiers: [String]) async {
        center.removeDeliveredNotifications(withIdentifiers: identifiers)
        onEvent(.withdrawn(count: identifiers.count))
    }

    /// Os identificadores dos avisos da app que ainda estão no Notification Center.
    public func deliveredIdentifiers() async -> [String] {
        await center.deliveredNotifications().map(\.request.identifier)
    }

    // O delegado. Com o painel aberto a app pode estar em primeiro plano: sem
    // esta resposta o macOS não apresentaria o aviso.
    public func userNotificationCenter(
        _ center: UNUserNotificationCenter, willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        onEvent(.willPresent)
        completionHandler([.banner, .list, .sound])
    }

    // O clique fecha o aviso, e a app retira-o.
    public func userNotificationCenter(
        _ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        center.removeDeliveredNotifications(withIdentifiers: [response.notification.request.identifier])
        onEvent(.clicked)
        completionHandler()
    }
}
