import Foundation

/// Um aviso da app, pronto a entregar ao macOS. O identificador vem da
/// situação: um aviso com o identificador de outro já entregue substitui-o, e é
/// por ele que se retira, mesmo depois de a app reiniciar.
public struct AppNotification: Hashable, Sendable {
    public let identifier: String
    /// O facto, com o número ou o estado à cabeça.
    public let title: String
    /// A conta e o pool.
    public let body: String
    /// «Sample data», com dados fictícios; `nil` num aviso verdadeiro.
    public let subtitle: String?
    /// Se toca o som de notificação por omissão do macOS.
    public let playsDefaultSound: Bool

    public init(identifier: String, title: String, body: String, subtitle: String? = nil, playsDefaultSound: Bool) {
        self.identifier = identifier
        self.title = title
        self.body = body
        self.subtitle = subtitle
        self.playsDefaultSound = playsDefaultSound
    }
}

/// O que o macOS diz da autorização de notificações da app.
public enum NotificationAuthorization: Hashable, Sendable {
    /// O pedido ainda não foi feito, ou ficou sem resposta.
    case notDetermined
    /// Recusada, ou desligada nas Definições.
    case denied
    case authorized
}

/// A costura da entrega das notificações: quem envia e retira os avisos. O
/// adaptador real fala com o `UNUserNotificationCenter` e só se cria no ponto de
/// entrada; os testes usam um falso.
public protocol NotificationDelivery: Sendable {
    func authorization() async -> NotificationAuthorization

    /// Pede a autorização. O macOS só mostra o pedido uma vez; depois responde
    /// logo com o que ficou decidido. Diz se os avisos ficaram autorizados.
    func requestAuthorization() async -> Bool

    /// Entrega o aviso já. Lança quando o macOS o recusa, como faz sem autorização.
    func deliver(_ notification: AppNotification) async throws

    /// Retira os avisos do Notification Center. Ignora os que já lá não estão.
    func withdraw(identifiers: [String]) async

    /// Os identificadores dos avisos da app que ainda estão no Notification Center.
    func deliveredIdentifiers() async -> [String]
}
