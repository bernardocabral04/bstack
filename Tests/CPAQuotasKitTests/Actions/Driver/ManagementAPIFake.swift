import Foundation
import Synchronization

@testable import CPAQuotasKit

// O falso da API de gestão: um transporte HTTP que responde, sem rede, às rotas
// da leitura e das três ações com efeito, e guarda o estado entre pedidos como
// o serviço faz. É o «falso do `swift test`» das ações. As contas são fictícias.

/// Uma conta fictícia num pool do falso.
struct FakeCredential: Sendable {
    var name: String
    var provider = "claude"
    var email: String
    var disabled = false
    /// `nil`: a conta não traz o campo, e vale 0.
    var priority: Int? = 1
    /// O token expirou: a conta fica a reautenticar.
    var tokenExpired = false
    /// A percentagem usada da janela de 7 dias, quando a conta tem medição.
    var usedPercent: Double?
    /// Os campos que uma escrita em `credentials/fields` trouxe a mais.
    var extraFields: [String: String] = [:]

    init(_ email: String, provider: String = "claude", disabled: Bool = false, priority: Int? = 1, tokenExpired: Bool = false) {
        self.name = "\(provider)-\(email)"
        self.provider = provider
        self.email = email
        self.disabled = disabled
        self.priority = priority
        self.tokenExpired = tokenExpired
    }

    /// O `id` que o pool dá à conta.
    var id: String { "id-\(name)" }

    var json: String {
        var replaced = ["id": "\"\(id)\"", "disabled": "\(disabled)"]
        var removed: Set<String> = []
        if let priority { replaced["priority"] = "\(priority)" } else { removed.insert("priority") }
        if tokenExpired { replaced["access_token_expires_at"] = "\"2026-12-16T09:00:00Z\"" }
        if disabled { replaced["status"] = "\"disabled\"" }
        if let usedPercent {
            replaced["quota"] = """
                {"observed_at": "2026-12-16T11:55:00Z", "signals": {\
                "anthropic-ratelimit-unified-7d-utilization": "\(usedPercent / 100)", \
                "anthropic-ratelimit-unified-7d-reset": "1797854400"}}
                """
        }
        return accountJSON(name: name, provider: provider, email: email, replacing: replaced, removing: removed)
    }
}

/// Como o falso trata uma escrita.
enum FakeWriteBehaviour: Sendable {
    /// Recusa-a com este estado HTTP, sem a aplicar.
    case refuse(status: Int)
    /// Recusa-a por o pool ter bloqueado o Mac, sem a aplicar.
    case ban
    /// Aplica-a e não responde.
    case applyWithoutAnswer
    /// Não a aplica e não responde.
    case dropWithoutAnswer
    /// Responde 200 sem a aplicar.
    case acceptWithoutApplying
}

/// Como acaba o início de sessão que o falso recebe.
enum FakeSignIn: Sendable {
    /// Entrou a conta esperada.
    case expectedAccount
    /// Entrou outra conta: o serviço recusa sem gravar nada.
    case anotherAccount
}

final class ManagementAPIFake: ManagementTransport {
    private struct Session {
        var pool: Pool
        var name: String
        var status = "wait"
        var error: String?
    }

    private struct State {
        var pools: [Pool: [FakeCredential]]
        var versions: [Pool: String?] = [:]
        var unreachable: Set<Pool> = []
        var requests: [ManagementRequest] = []
        var writeBehaviours: [FakeWriteBehaviour] = []
        var confirmsTarget = true
        var signIn = FakeSignIn.expectedAccount
        var sessions: [String: Session] = [:]
        var cancelledSessions: [String] = []
        var nextState = 1
        var triggers: [(matches: @Sendable (ManagementRequest) -> Bool, run: @Sendable (ManagementAPIFake) -> Void)] = []
        var holds: (@Sendable (ManagementRequest) -> Bool)?
        var held: [CheckedContinuation<Void, Never>] = []
    }

    private let state: Mutex<State>
    private let keys: [Pool: String]

    init(_ pools: [Pool: [FakeCredential]], keys: [Pool: String] = FakeKeychain.allKeys) {
        state = Mutex(State(pools: pools))
        self.keys = keys
    }

    // MARK: - O que o teste lhe diz

    /// Muda uma conta do pool, como outra pessoa a mudaria por fora da app.
    func change(_ email: String, in pool: Pool, _ change: @Sendable (inout FakeCredential) -> Void) {
        state.withLock { state in
            guard let index = state.pools[pool]?.firstIndex(where: { $0.email == email }) else { return }
            change(&state.pools[pool]![index])
        }
    }

    func remove(_ email: String, from pool: Pool) {
        state.withLock { $0.pools[pool]?.removeAll { $0.email == email } }
    }

    func add(_ credential: FakeCredential, to pool: Pool) {
        state.withLock { $0.pools[pool, default: []].append(credential) }
    }

    /// O pool deixa de responder, ou volta a responder.
    func setUnreachable(_ pool: Pool, _ unreachable: Bool = true) {
        state.withLock { state in
            if unreachable { state.unreachable.insert(pool) } else { state.unreachable.remove(pool) }
        }
    }

    /// A versão que o pool diz; `nil` para não dizer nenhuma.
    func setVersion(_ version: String?, of pool: Pool) {
        state.withLock { $0.versions[pool] = .some(version) }
    }

    /// As próximas escritas, por ordem, comportam-se assim; as seguintes são aceites.
    func nextWrites(_ behaviours: FakeWriteBehaviour...) {
        state.withLock { $0.writeBehaviours = behaviours }
    }

    /// Se `oauth/auth-url` confirma o alvo com `target_auth_id`.
    func setConfirmsTarget(_ confirms: Bool) {
        state.withLock { $0.confirmsTarget = confirms }
    }

    func setSignIn(_ signIn: FakeSignIn) {
        state.withLock { $0.signIn = signIn }
    }

    /// Corre uma vez, imediatamente antes de responder ao primeiro pedido que
    /// cumpra a condição: é assim que um teste muda o pool a meio de uma ação.
    func before(
        _ matches: @escaping @Sendable (ManagementRequest) -> Bool, _ run: @escaping @Sendable (ManagementAPIFake) -> Void
    ) {
        state.withLock { $0.triggers.append((matches, run)) }
    }

    /// Os pedidos que cumpram a condição ficam sem resposta até `release()`: é
    /// assim que um teste vê a janela a meio de um passo.
    func hold(_ matches: @escaping @Sendable (ManagementRequest) -> Bool) {
        state.withLock { $0.holds = matches }
    }

    func release() {
        let held = state.withLock { state in
            state.holds = nil
            defer { state.held = [] }
            return state.held
        }
        for continuation in held { continuation.resume() }
    }

    // MARK: - O que o teste lhe pergunta

    var requests: [ManagementRequest] { state.withLock { $0.requests } }

    /// Os pedidos que não são a listagem: as escritas e o início de sessão.
    var actionRequests: [ManagementRequest] { requests.filter { $0.path != ManagementAPIFake.listingPath } }

    /// Os pedidos que o pool recebeu depois do primeiro que cumpre a condição.
    func requests(to pool: Pool, after matches: (ManagementRequest) -> Bool) -> [ManagementRequest] {
        Array(requests.drop { !matches($0) }.dropFirst()).filter { $0.pool == pool }
    }

    func listingReads(of pool: Pool? = nil) -> Int {
        requests.count { $0.path == ManagementAPIFake.listingPath && (pool == nil || $0.pool == pool) }
    }

    func credential(_ email: String, in pool: Pool) -> FakeCredential? {
        state.withLock { $0.pools[pool]?.first { $0.email == email } }
    }

    /// Todas as credenciais do pool com esse endereço: mais de uma quando o `name` está repetido.
    func credentials(_ email: String, in pool: Pool) -> [FakeCredential] {
        state.withLock { $0.pools[pool]?.filter { $0.email == email } ?? [] }
    }

    var cancelledSessions: [String] { state.withLock { $0.cancelledSessions } }

    static let listingPath = "/v8/management/credentials"

    // MARK: - O transporte

    func send(_ request: ManagementRequest) async throws(TransportFailure) -> ManagementResponse {
        let triggered = state.withLock { state in
            state.requests.append(request)
            let ready = state.triggers.filter { $0.matches(request) }.prefix(1).map(\.run)
            if !ready.isEmpty, let index = state.triggers.firstIndex(where: { $0.matches(request) }) {
                state.triggers.remove(at: index)
            }
            return ready
        }
        for run in triggered { run(self) }
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            let holds = state.withLock { state in
                guard state.holds?(request) == true else { return false }
                state.held.append(continuation)
                return true
            }
            if !holds { continuation.resume() }
        }

        let answer: Result<ManagementResponse, TransportFailure> = state.withLock { state in
            if state.unreachable.contains(request.pool) { return .failure(.noConnection) }
            // Como no serviço, a entrega do retorno não passa pela chave de
            // gestão: protege-a o `state`.
            let isCallback = request.method == .post && request.path == "/v8/management/oauth/callback"
            guard isCallback || request.headers["Authorization"] == "Bearer \(keys[request.pool] ?? "")" else {
                return .success(Self.json(401, #"{"error": "invalid management key"}"#))
            }
            return Self.answer(request, &state)
        }
        return try answer.get()
    }

    private static func answer(
        _ request: ManagementRequest, _ state: inout State
    ) -> Result<ManagementResponse, TransportFailure> {
        let pool = request.pool
        switch (request.method, request.path) {
        case (.get, listingPath):
            var headers = ["Content-Type": "application/json"]
            if let version = state.versions[pool] ?? "8.1.27" { headers["X-CPA-VERSION"] = version }
            let files = (state.pools[pool] ?? []).map(\.json).joined(separator: ", ")
            return .success(ManagementResponse(status: 200, headers: headers, body: Data("{\"files\": [\(files)]}".utf8)))

        case (.patch, "/v8/management/credentials/status"), (.patch, "/v8/management/credentials/fields"):
            guard let fields = body(of: request), let name = fields["name"] as? String,
                let index = state.pools[pool]?.firstIndex(where: { $0.name == name })
            else { return .success(json(404, #"{"error": "auth file not found"}"#)) }
            let behaviour = state.writeBehaviours.isEmpty ? nil : state.writeBehaviours.removeFirst()
            switch behaviour {
            case .refuse(let status): return .success(json(status, #"{"error": "refused"}"#))
            case .ban:
                return .success(
                    json(403, #"{"error": "IP banned due to too many failed attempts. Try again in 29m58s"}"#))
            case .dropWithoutAnswer: return .failure(.timedOut)
            case .acceptWithoutApplying: return .success(json(200, #"{"status": "ok"}"#))
            case .applyWithoutAnswer, nil: break
            }
            for (field, value) in fields where field != "name" {
                switch (request.path.hasSuffix("status"), field, value) {
                case (true, "disabled", let disabled as Bool): state.pools[pool]![index].disabled = disabled
                case (false, "priority", let priority as Int): state.pools[pool]![index].priority = priority
                // O serviço grava como campo da conta qualquer outra chave que receba.
                default: state.pools[pool]![index].extraFields[field] = "\(value)"
                }
            }
            if case .applyWithoutAnswer = behaviour { return .failure(.timedOut) }
            return .success(json(200, #"{"status": "ok"}"#))

        case (.get, "/v8/management/oauth/auth-url"):
            let name = request.query.first { $0.name == "name" }?.value
            let provider = request.query.first { $0.name == "provider" }?.value
            guard let credential = state.pools[pool]?.first(where: { $0.name == name }) else {
                return .success(json(404, #"{"error": "auth file not found"}"#))
            }
            guard credential.provider == provider else {
                return .success(json(400, #"{"error": "provider does not match target credential"}"#))
            }
            let session = "fake-state-\(state.nextState)"
            state.nextState += 1
            state.sessions[session] = Session(pool: pool, name: credential.name)
            let target = state.confirmsTarget ? #", "target_auth_id": "\#(credential.id)""# : ""
            return .success(
                json(
                    200,
                    #"{"status": "ok", "url": "https://sign-in.example.com/authorize?state=\#(session)", "state": "\#(session)"\#(target)}"#
                ))

        case (.post, "/v8/management/oauth/callback"):
            let fields = body(of: request) ?? [:]
            let returned = (fields["redirect_url"] as? String).flatMap { URLComponents(string: $0) }
            let session =
                fields["state"] as? String ?? returned?.queryItems?.first { $0.name == "state" }?.value ?? ""
            guard state.sessions[session] != nil else {
                return .success(json(404, #"{"error": "unknown or expired state"}"#))
            }
            switch state.signIn {
            case .expectedAccount:
                state.sessions[session]!.status = "ok"
            case .anotherAccount:
                state.sessions[session]!.status = "error"
                state.sessions[session]!.error = "Authenticated account does not match target credential"
            }
            return .success(json(200, #"{"status": "ok"}"#))

        case (.get, "/v8/management/oauth/status"):
            let session = request.query.first { $0.name == "state" }?.value ?? ""
            guard let found = state.sessions[session] else {
                return .success(json(404, #"{"error": "unknown or expired state"}"#))
            }
            let error = found.error.map { #", "error": "\#($0)""# } ?? ""
            return .success(json(200, #"{"status": "\#(found.status)"\#(error)}"#))

        case (.delete, "/v8/management/oauth/session"):
            let session = request.query.first { $0.name == "state" }?.value ?? ""
            guard state.sessions.removeValue(forKey: session) != nil else {
                return .success(json(404, #"{"error": "unknown or expired state"}"#))
            }
            state.cancelledSessions.append(session)
            return .success(json(200, #"{"status": "ok"}"#))

        default:
            return .success(json(404, #"{"error": "not found"}"#))
        }
    }

    private static func body(of request: ManagementRequest) -> [String: Any]? {
        request.body.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
    }

    private static func json(_ status: Int, _ body: String) -> ManagementResponse {
        ManagementResponse(status: status, headers: ["Content-Type": "application/json"], body: Data(body.utf8))
    }
}
