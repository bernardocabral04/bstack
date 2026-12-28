import CPAQuotasKit
import Foundation
import os

/// Os adaptadores reais da leitura: as definições da pasta da app, o Keychain e o
/// transporte HTTP. Declaram-se na biblioteca e só aqui, no ponto de entrada, se
/// criam: a app arrancada sem argumentos e a verificação do contrato leem os
/// pools com eles. Creating them also sets the active pools of the process, so it
/// has to happen before anything else reads `Pool.allCases`.
struct LiveAdapters {
    let transport: URLSessionTransport
    let keychain: SystemKeychain

    /// - Parameter report: what to do with a problem that would otherwise look
    ///   like a pool that is down, or like no pools at all.
    init(report: @escaping @Sendable (ReaderProblem) -> Void) {
        let settings = SettingsFile(folder: .inLibrary(of: FileManager.default.homeDirectoryForCurrentUser))
        // Without settings that can be trusted there are no pools: nothing is
        // asked, and what the app saved stays as it is.
        do {
            Pool.configure(try settings.pools())
        } catch {
            Pool.configure([])
            report(.settings(error))
        }
        transport = URLSessionTransport(
            settings: settings,
            onSecurityPolicyBlock: { report(.plainHTTPBlocked($0)) },
            onUntrustedServer: { report(.untrustedServer($0)) })
        keychain = SystemKeychain()
    }

    /// Os adaptadores da app: cada problema fica no registo.
    init(log: ReaderLog) {
        self.init(report: log.problem)
    }
}

/// A problem on this Mac's side that stops the app from reading the pools.
enum ReaderProblem: Sendable {
    case settings(PoolSettingsError)
    case plainHTTPBlocked(Pool)
    case untrustedServer(Pool)

    /// It never carries an address, a key or a system error: only a pool name.
    var message: String {
        switch self {
        case .settings(.missing): "no pool settings; run the keys script and start the app again"
        case .settings(.unreadable): "the pool settings cannot be read; no pool is used"
        case .settings(.invalidPoolName): "the pool settings have an invalid pool name; no pool is used"
        case .plainHTTPBlocked(let pool): "macOS blocked plain HTTP to \(pool.name)"
        case .untrustedServer(let pool): "macOS did not accept the HTTPS connection or certificate of \(pool.name)"
        }
    }
}

/// O registo da leitura, no registo unificado do macOS. Nenhuma linha leva um
/// endereço, uma chave nem uma percentagem: só o nome de um pool e segundos.
struct ReaderLog: Sendable {
    private let logger = Logger(subsystem: "org.cpa-management.quotas", category: "reader")

    /// Um disparo da cadência de 2 minutos, com o atraso em relação ao esperado.
    func cadenceFired(delay: TimeInterval) {
        let seconds = delay.formatted(.number.precision(.fractionLength(1)).locale(Locale(identifier: "en_US_POSIX")))
        logger.notice("cadence: fired \(seconds, privacy: .public) s late")
    }

    func problem(_ problem: ReaderProblem) {
        logger.error("reader: \(problem.message, privacy: .public)")
    }
}
