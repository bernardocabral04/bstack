import Foundation
import Synchronization

/// O leitor da API de gestão: lê a listagem das contas de cada pool e diz como
/// cada um foi lido.
///
/// A leitura do painel e a leitura à volta de uma ação com efeito são este mesmo
/// código. Para ler só usa a listagem das contas. Corta ele próprio cada pedido
/// aos 5 s, nunca envia um pedido sem chave e nunca repete uma chave rejeitada.
///
/// É também por ele que saem os pedidos de uma ação com efeito, que o condutor
/// das ações escolhe: assim o que um pool disse da chave vale para todos os
/// pedidos, de leitura e de escrita.
public actor ManagementReader: PoolReader {
    /// O corte de cada pedido, em segundos.
    public static let requestTimeout: TimeInterval = 5

    /// O único caminho que o leitor lê: a listagem das contas.
    static let listingPath = "/v8/management/credentials"

    private let transport: any ManagementTransport
    private let keychain: any ManagementKeychain

    /// Os pools sem acesso a que o leitor deixou de perguntar, com a razão e a
    /// chave que estava guardada quando o pool a deu. Só a chave rejeitada e o
    /// bloqueio ficam aqui: são os que, perguntados outra vez, podem fazer o
    /// pool bloquear o Mac.
    private var holds: [Pool: (reason: NoAccessReason, key: ManagementKey)] = [:]

    public init(transport: any ManagementTransport, keychain: any ManagementKeychain) {
        self.transport = transport
        self.keychain = keychain
    }

    public func refresh(at now: Date) async -> Refresh {
        let keys = keychain.managementKeys()
        // Os pedidos correm em paralelo, um por pool.
        let attempts = await withTaskGroup(of: (Pool, PoolReadAttempt).self) { group in
            for pool in Pool.allCases {
                group.addTask { (pool, await self.read(pool, key: keys[pool], at: now)) }
            }
            var attempts: [Pool: PoolReadAttempt] = [:]
            for await (pool, attempt) in group { attempts[pool] = attempt }
            return attempts
        }
        return Refresh(attempts: attempts, failure: Self.failure(of: attempts))
    }

    public func read(_ pool: Pool, at now: Date) async -> PoolReadAttempt {
        await read(pool, key: keychain.managementKeys()[pool], at: now)
    }

    // MARK: - Um pool

    private func read(_ pool: Pool, key: ManagementKey?, at now: Date) async -> PoolReadAttempt {
        // Sem chave não há pedido. O que o pool disse da chave anterior fica:
        // guardá-la outra vez não a faz ser enviada de novo.
        guard let key else { return .noAccess(.noKey) }
        if let held = heldReason(for: pool, key: key, at: now) { return .noAccess(held) }
        holds[pool] = nil

        let read: PoolReadAttempt
        switch await Self.cut(Self.listingRequest(to: pool, key: key), on: transport) {
        case .success(let response): read = Self.classify(response, from: pool, at: now)
        case .failure(.timedOut): read = .failed(.timedOut)
        case .failure(.noConnection): read = .failed(.noConnection)
        }
        // A API de gestão desligada, a versão antiga e uma resposta desconhecida
        // não ficam retidas: o pool volta a ser perguntado na consulta seguinte.
        if case .noAccess(let reason) = read { hold(pool, for: reason, key: key) }
        return read
    }

    /// A razão por que o leitor deixou de perguntar a este pool, enquanto valer.
    private func heldReason(for pool: Pool, key: ManagementKey, at now: Date) -> NoAccessReason? {
        guard let hold = holds[pool] else { return nil }
        if case .blocked(let until) = hold.reason {
            // O bloqueio é ao Mac e não à chave: até à hora que o pool indicou
            // não há pedido, seja qual for a chave guardada.
            return now < until ? hold.reason : nil
        }
        // A chave rejeitada não se repete enquanto for a guardada.
        return hold.key == key ? hold.reason : nil
    }

    /// Só a chave rejeitada e o bloqueio ficam retidos.
    private func hold(_ pool: Pool, for reason: NoAccessReason, key: ManagementKey) {
        switch reason {
        case .keyRejected, .blocked: holds[pool] = (reason, key)
        case .noKey, .managementAPIOff, .oldVersion, .unexpectedResponse: break
        }
    }

    // MARK: - Os pedidos de uma ação com efeito

    /// O que deu um pedido de uma ação com efeito.
    enum KeyedAnswer: Sendable {
        /// O pool respondeu, com o que for.
        case answered(ManagementResponse)
        /// Sem resposta dentro do corte.
        case noAnswer
        /// O pool está sem acesso: falta a chave, o leitor deixou de lhe
        /// perguntar, ou foi esta resposta que rejeitou a chave ou bloqueou o Mac.
        case noAccess(NoAccessReason)
    }

    /// Envia a um pool um pedido de uma ação com efeito, com a chave de gestão
    /// guardada e o corte dos 5 s, pela mesma disciplina das leituras: sem chave
    /// não há pedido, um pool retido não recebe nenhum, e uma chave rejeitada ou
    /// um bloqueio nesta resposta ficam retidos para todos os pedidos seguintes,
    /// leituras incluídas.
    func send(
        to pool: Pool,
        method: ManagementRequest.Method,
        path: String,
        query: [URLQueryItem] = [],
        contentType: String? = nil,
        body: Data? = nil,
        at now: Date
    ) async -> KeyedAnswer {
        guard let key = keychain.managementKeys()[pool] else { return .noAccess(.noKey) }
        if let held = heldReason(for: pool, key: key, at: now) { return .noAccess(held) }
        var headers = ["Authorization": "Bearer \(key.value)"]
        if let contentType { headers["Content-Type"] = contentType }
        let request = ManagementRequest(
            pool: pool, method: method, path: path, query: query, headers: headers, body: body,
            timeout: Self.requestTimeout)
        guard case .success(let response) = await Self.cut(request, on: transport) else { return .noAnswer }
        switch response.status {
        case 401:
            hold(pool, for: .keyRejected, key: key)
            return .noAccess(.keyRejected)
        case 403:
            guard let duration = BlockNotice.duration(in: response.body) else { return .answered(response) }
            let reason = NoAccessReason.blocked(until: now.addingTimeInterval(duration))
            hold(pool, for: reason, key: key)
            return .noAccess(reason)
        default:
            return .answered(response)
        }
    }

    // MARK: - O pedido

    /// O pedido da listagem das contas de um pool, com a sua chave de gestão. É o
    /// único pedido de leitura: a consulta, a leitura à volta de uma ação e a
    /// verificação do contrato pedem todas isto.
    static func listingRequest(to pool: Pool, key: ManagementKey) -> ManagementRequest {
        ManagementRequest(
            pool: pool,
            method: .get,
            path: listingPath,
            headers: ["Authorization": "Bearer \(key.value)"],
            timeout: requestTimeout
        )
    }

    // MARK: - O corte

    /// Envia o pedido e corta-o ao fim de `request.timeout`: a resposta, ou tempo
    /// esgotado. O corte é do leitor e não depende de o transporte o cumprir: um
    /// transporte que nunca devolve fica para trás, cancelado.
    static func cut(
        _ request: ManagementRequest,
        on transport: any ManagementTransport
    ) async -> Result<ManagementResponse, TransportFailure> {
        await withCheckedContinuation { continuation in
            // Quem chegar primeiro, a resposta ou o corte, é quem responde.
            let pending = Mutex<CheckedContinuation<Result<ManagementResponse, TransportFailure>, Never>?>(continuation)
            let finish: @Sendable (Result<ManagementResponse, TransportFailure>) -> Void = { result in
                pending.withLock { pending in
                    defer { pending = nil }
                    return pending
                }?.resume(returning: result)
            }
            let send = Task { @Sendable in
                do throws(TransportFailure) {
                    finish(.success(try await transport.send(request)))
                } catch {
                    finish(.failure(error))
                }
            }
            let deadline = Task { @Sendable in
                do { try await Task.sleep(for: .seconds(request.timeout)) } catch { return }
                finish(.failure(.timedOut))
                send.cancel()
            }
            // Com a resposta dada, o corte já não tem o que esperar.
            Task {
                await send.value
                deadline.cancel()
            }
        }
    }

    // MARK: - Como o pool foi lido

    /// Diz como um pool foi lido, pela resposta que deu.
    static func classify(
        _ response: ManagementResponse, from pool: Pool, at now: Date
    ) -> PoolReadAttempt {
        switch response.status {
        case 200:
            // Um pool antigo é um pool sem acesso, seja qual for a forma da resposta.
            if let version = version(in: response.headers), version < .minimumReadable {
                return .noAccess(.oldVersion)
            }
            switch ListingDecoder.decode(body: response.body, headers: response.headers, pool: pool, now: now) {
            case .unknownAnswer:
                return .noAccess(.unexpectedResponse)
            case .listing(let listing):
                let isPartial =
                    listing.unreadableAccountCount > 0 || listing.accounts.contains { $0.state == .unknown }
                return isPartial ? .partial(listing) : .read(listing)
            }
        case 401:
            return .noAccess(.keyRejected)
        case 403:
            // O bloqueio por falhas de autenticação diz por quanto tempo; qualquer
            // outro 403 é a gestão remota desligada ou sem chave definida no pool.
            if let duration = BlockNotice.duration(in: response.body) {
                return .noAccess(.blocked(until: now.addingTimeInterval(duration)))
            }
            return .noAccess(.managementAPIOff)
        case 404:
            return .noAccess(.managementAPIOff)
        case 500...599:
            return .failed(.serverError)
        default:
            return .noAccess(.unexpectedResponse)
        }
    }

    private static func version(in headers: [String: String]) -> CPAVersion? {
        let name = ListingDecoder.versionHeader.lowercased()
        return headers.first { $0.key.lowercased() == name }.flatMap { CPAVersion($0.value) }
    }

    // MARK: - A consulta falhada

    /// A razão de uma consulta em que nenhum pool foi lido.
    ///
    /// Com razões diferentes nos pools vale a primeira desta ordem: sem
    /// ligação (um pool recusou a ligação ou deu um erro seu), tempo esgotado,
    /// formato inesperado (um pool respondeu e a app não o sabe ler), sem chaves.
    private static func failure(of attempts: [Pool: PoolReadAttempt]) -> RefreshFailure {
        var reasons: Set<RefreshFailure> = []
        for attempt in attempts.values {
            switch attempt {
            case .read, .partial: break
            case .failed(.timedOut): reasons.insert(.timedOut)
            case .failed(.noConnection), .failed(.serverError): reasons.insert(.noConnection)
            case .noAccess(.noKey), .noAccess(.keyRejected), .noAccess(.blocked): reasons.insert(.noKeys)
            case .noAccess(.managementAPIOff), .noAccess(.oldVersion), .noAccess(.unexpectedResponse):
                reasons.insert(.unexpectedFormat)
            }
        }
        let order: [RefreshFailure] = [.noConnection, .timedOut, .unexpectedFormat, .noKeys]
        return order.first(where: reasons.contains) ?? .noKeys
    }
}

/// O aviso com que um pool diz que bloqueou o Mac: «IP banned due to too many
/// failed attempts. Try again in 29m58s».
enum BlockNotice {
    /// O bloqueio do CLIProxyAPI: vale quando o aviso não traz uma duração que se leia.
    static let defaultDuration: TimeInterval = 30 * 60

    /// Os segundos que faltam para o bloqueio acabar; `nil` quando a resposta não
    /// é o aviso do bloqueio.
    static func duration(in body: Data) -> TimeInterval? {
        let text = String(decoding: body, as: UTF8.self)
        guard text.range(of: "IP banned", options: .caseInsensitive) != nil else { return nil }
        guard let marker = text.range(of: "Try again in ", options: .caseInsensitive) else {
            return defaultDuration
        }
        // A duração vem como o Go a escreve: «29m58s», «1h0m0s», «1.5s», «850ms».
        var seconds: TimeInterval = 0
        var found = false
        var rest = text[marker.upperBound...]
        while let match = rest.prefixMatch(of: /([0-9]+(?:\.[0-9]+)?)(h|ms|µs|us|ns|m|s)/) {
            guard let number = Double(match.1) else { break }
            switch match.2 {
            case "h": seconds += number * 3600
            case "m": seconds += number * 60
            case "s": seconds += number
            case "ms": seconds += number / 1000
            // Menos de um milésimo de segundo: o bloqueio está a acabar.
            default: seconds += number / 1_000_000
            }
            found = true
            rest = rest[match.range.upperBound...]
        }
        // A app volta a perguntar no segundo inteiro a seguir ao fim do bloqueio.
        return found ? seconds.rounded(.up) : defaultDuration
    }
}
