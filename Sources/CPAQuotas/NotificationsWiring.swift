import AppKit
import CPAQuotasKit
import os

/// Os avisos da app, montados no ponto de entrada: o adaptador real das
/// notificações, a memória dos avisos na pasta da app e o despacho que segue a
/// loja de estado. O adaptador real só se cria aqui.
///
/// Sem argumentos a memória é o ficheiro da pasta da app. Com `--fixture` fica
/// só em memória: os avisos levam o subtítulo «Sample data» e identificador
/// próprio, cada arranque retira os que o anterior deixou e a app não escreve
/// nada em disco. No ensaio os avisos levam as mesmas marcas e a memória é o
/// ficheiro da pasta do ensaio: as marcas não dependem da memória. Sem loja não
/// há avisos: nada se cria e nada se pede.
@MainActor
struct NotificationsWiring {
    /// O que o rodapé mostra dos avisos: «Notifications off» e «Open Settings».
    let status: NotificationsStatus

    /// - Parameters:
    ///   - isSampleData: os avisos levam as marcas dos dados fictícios.
    ///   - memoryFolder: a pasta onde fica o ficheiro da memória dos avisos;
    ///     `nil` quando ela fica só em memória.
    init(following store: StateStore?, isSampleData: Bool, memoryFolder: AppFolder?) {
        let status = NotificationsStatus(openSettings: Self.openNotificationSettings)
        self.status = status
        guard let store else { return }

        let log = NotificationsLog()
        log.launched()
        let delivery = SystemNotificationCenter { event in log.record(event) }
        let memoryFile = memoryFolder.map { SituationMemoryFile(folder: $0.url) }
        let dispatcher = NotificationDispatcher(
            delivery: delivery, memoryFile: memoryFile, marking: isSampleData ? .sampleData : .real,
            region: { RegionSettings(locale: .current, timeZone: .current) })
        dispatcher.onAuthorizationChange = { authorization in
            log.authorization(authorization)
            status.isOff = authorization == .denied
        }
        dispatcher.onMemoryNotSaved = { log.memoryNotSaved() }
        // O arranque pede a autorização, uma vez, e não espera pela resposta.
        dispatcher.launch()
        dispatcher.follow(store)
    }

    /// Abre as Definições › Notificações, na linha da app quando o macOS a conhece.
    private static func openNotificationSettings() {
        var address = "x-apple.systempreferences:com.apple.Notifications-Settings.extension"
        if let identifier = Bundle.main.bundleIdentifier { address += "?id=\(identifier)" }
        guard let url = URL(string: address) else { return }
        NSWorkspace.shared.open(url)
    }
}

/// O registo dos avisos, no registo unificado do macOS. Nenhuma linha leva um
/// endereço, uma percentagem nem o texto de um aviso: só o que aconteceu e contagens.
struct NotificationsLog: Sendable {
    private let logger = Logger(subsystem: "org.cpa-management.quotas", category: "notifications")

    /// O arranque, com quem lançou a app: o LaunchAgent ou outra coisa.
    func launched() {
        let service = ProcessInfo.processInfo.environment["XPC_SERVICE_NAME"] ?? "none"
        logger.notice("launched · service \(service, privacy: .public)")
    }

    func authorization(_ authorization: NotificationAuthorization) {
        let name =
            switch authorization {
            case .notDetermined: "not determined"
            case .denied: "denied"
            case .authorized: "authorized"
            }
        logger.notice("authorization: \(name, privacy: .public)")
    }

    func memoryNotSaved() {
        logger.error("memory: could not be saved · nothing sent")
    }

    func record(_ event: SystemNotificationEvent) {
        switch event {
        case .handedOver: logger.notice("notification: handed to macOS")
        case .refused: logger.notice("notification: refused by macOS")
        case .withdrawn(let count): logger.notice("notification: withdrawal asked for \(count, privacy: .public)")
        case .willPresent: logger.notice("notification: macOS asked how to present it")
        case .clicked: logger.notice("notification: clicked and withdrawn")
        }
    }
}
