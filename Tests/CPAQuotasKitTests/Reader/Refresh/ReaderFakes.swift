import Foundation
import Synchronization

@testable import CPAQuotasKit

// Os falsos das costuras do leitor: o transporte HTTP e o Keychain.

/// O que o transporte falso responde a um pool.
enum FakeAnswer: Sendable {
    case response(status: Int, headers: [String: String], body: Data)
    case failure(TransportFailure)
    /// O pool nunca responde, nem quando o pedido é cancelado.
    case never

    /// Uma listagem aceite, com a versão dada no cabeçalho.
    static func listing(_ body: Data, version: String? = "8.1.27") -> FakeAnswer {
        var headers = ["Content-Type": "application/json"]
        if let version { headers["X-CPA-VERSION"] = version }
        return .response(status: 200, headers: headers, body: body)
    }

    /// Uma resposta de erro com o corpo dado.
    static func status(_ status: Int, body: String = "") -> FakeAnswer {
        .response(status: status, headers: [:], body: Data(body.utf8))
    }
}

/// Um transporte HTTP falso: responde a cada pool o que o teste lhe deu e guarda
/// os pedidos que recebeu. Nunca toca na rede.
final class FakeTransport: ManagementTransport {
    private struct State {
        var answers: [Pool: FakeAnswer] = [:]
        var requests: [ManagementRequest] = []
        /// Quantos pedidos têm de estar em curso ao mesmo tempo antes de algum ter resposta.
        var gate = 0
        var waiting: [CheckedContinuation<Void, Never>] = []
    }

    private let state = Mutex(State())

    init(_ answers: [Pool: FakeAnswer] = [:]) {
        state.withLock { $0.answers = answers }
    }

    /// Os pedidos recebidos, pela ordem de chegada.
    var requests: [ManagementRequest] { state.withLock { $0.requests } }

    func requests(to pool: Pool) -> [ManagementRequest] { requests.filter { $0.pool == pool } }

    func answer(_ pool: Pool, with answer: FakeAnswer) {
        state.withLock { $0.answers[pool] = answer }
    }

    /// Só responde quando houver `count` pedidos em curso ao mesmo tempo: pedidos
    /// feitos um a seguir ao outro nunca teriam resposta.
    func answerOnlyWhenInFlight(_ count: Int) {
        state.withLock { $0.gate = count }
    }

    func send(_ request: ManagementRequest) async throws(TransportFailure) -> ManagementResponse {
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            let ready: [CheckedContinuation<Void, Never>] = state.withLock { state in
                state.requests.append(request)
                state.waiting.append(continuation)
                guard state.waiting.count >= state.gate else { return [] }
                defer { state.waiting = [] }
                return state.waiting
            }
            for waiting in ready { waiting.resume() }
        }
        let answer = state.withLock { $0.answers[request.pool] }
        switch answer {
        case .response(let status, let headers, let body):
            return ManagementResponse(status: status, headers: headers, body: body)
        case .failure(let failure):
            throw failure
        case .never:
            // Uma espera que o cancelamento do pedido não interrompe.
            await Task.detached { try? await Task.sleep(for: .seconds(30)) }.value
            throw .timedOut
        case nil:
            // Um pool a que o teste não deu resposta está desligado.
            throw .noConnection
        }
    }
}

/// Um Keychain falso: as chaves fictícias que o teste lhe der.
final class FakeKeychain: ManagementKeychain {
    private let keys: Mutex<[Pool: ManagementKey]>

    init(_ keys: [Pool: String] = FakeKeychain.allKeys) {
        self.keys = Mutex(keys.mapValues(ManagementKey.init))
    }

    /// Uma chave fictícia por pool.
    static let allKeys: [Pool: String] = [
        .personal: "fake-key-personal", .work: "fake-key-work", .studio: "fake-key-studio",
    ]

    func managementKeys() -> [Pool: ManagementKey] { keys.withLock { $0 } }

    func store(_ key: String?, for pool: Pool) {
        keys.withLock { $0[pool] = key.map(ManagementKey.init) }
    }
}

/// Uma listagem fictícia com uma conta Claude ativa.
func oneAccountBody(name: String = "claude-ana@example.com", email: String = "ana@example.com") -> Data {
    listingBody(accountJSON(name: name, email: email))
}

/// Um leitor sobre um transporte falso que responde aos três pools com uma listagem.
func readerWithThreePools(
    keychain: FakeKeychain = FakeKeychain()
) -> (reader: ManagementReader, transport: FakeTransport, keychain: FakeKeychain) {
    let transport = FakeTransport([
        .personal: .listing(oneAccountBody()),
        .work: .listing(oneAccountBody()),
        .studio: .listing(oneAccountBody()),
    ])
    return (ManagementReader(transport: transport, keychain: keychain), transport, keychain)
}
