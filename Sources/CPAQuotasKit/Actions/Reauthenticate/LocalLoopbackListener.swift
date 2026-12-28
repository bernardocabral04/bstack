import Foundation
import Network
import Synchronization

/// A escuta real do retorno do início de sessão: uma porta TCP só em
/// `127.0.0.1`, aberta só enquanto o fluxo dura.
///
/// Só o ponto de entrada a cria; nenhum teste abre uma porta verdadeira. Lê a
/// primeira linha de cada pedido do browser, responde-lhe com uma página vazia e
/// entrega o endereço completo a quem espera. Não confere o `state`: é o fluxo
/// que o faz.
public struct LocalLoopbackListener: LoopbackListener {
    public init() {}

    /// - Throws: `.portInUse` quando a porta não se consegue abrir. Uma porta
    ///   que não abre por outra razão dá o mesmo: o utilizador cola o endereço.
    public func listen(on port: Int) async throws(LoopbackListenerFailure) -> any LoopbackReturn {
        guard let endpointPort = NWEndpoint.Port(rawValue: UInt16(clamping: port)) else { throw .portInUse }
        let parameters = NWParameters.tcp
        parameters.requiredLocalEndpoint = .hostPort(host: .ipv4(.loopback), port: endpointPort)
        parameters.allowLocalEndpointReuse = false
        parameters.acceptLocalOnly = true
        guard let listener = try? NWListener(using: parameters) else { throw .portInUse }
        let listening = LoopbackListening(listener: listener, port: port)
        guard await listening.start() else { throw .portInUse }
        return listening
    }
}

/// Uma escuta em curso.
private final class LoopbackListening: LoopbackReturn {
    private struct State {
        var returns: [URL] = []
        var waiting: [CheckedContinuation<URL?, Never>] = []
        var started: CheckedContinuation<Bool, Never>?
        var isStopped = false
        /// As ligações do browser ainda abertas: fecham-se todas ao parar.
        var connections: [ObjectIdentifier: NWConnection] = [:]
    }

    /// O maior pedido que se lê: a primeira linha de um retorno cabe folgada.
    private static let maximumRequestLength = 16_384
    /// A resposta ao browser: uma página vazia, sem texto.
    private static let response = Data(
        "HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".utf8)

    private let listener: NWListener
    private let port: Int
    private let queue = DispatchQueue(label: "org.cpa-management.quotas.loopback")
    private let state = Mutex(State())

    init(listener: NWListener, port: Int) {
        self.listener = listener
        self.port = port
    }

    /// Abre a porta. `false` quando não abriu.
    func start() async -> Bool {
        await withCheckedContinuation { continuation in
            state.withLock { $0.started = continuation }
            listener.stateUpdateHandler = { [weak self] update in
                switch update {
                case .ready: self?.started(true)
                // Uma escuta à espera não abriu a porta: não se fica preso a ela.
                case .waiting, .failed, .cancelled: self?.started(false)
                default: break
                }
            }
            listener.newConnectionHandler = { [weak self] connection in self?.accept(connection) }
            listener.start(queue: queue)
        }
    }

    func next() async -> URL? {
        await withCheckedContinuation { continuation in
            let ready = state.withLock { state -> URL?? in
                if !state.returns.isEmpty { return .some(state.returns.removeFirst()) }
                if state.isStopped { return .some(nil) }
                state.waiting.append(continuation)
                return nil
            }
            if let ready { continuation.resume(returning: ready) }
        }
    }

    func stop() async {
        let (waiting, connections) = state.withLock { state in
            state.isStopped = true
            defer {
                state.waiting = []
                state.connections = [:]
            }
            return (state.waiting, Array(state.connections.values))
        }
        listener.cancel()
        for connection in connections { connection.cancel() }
        for continuation in waiting { continuation.resume(returning: nil) }
    }

    private func started(_ isReady: Bool) {
        let started = state.withLock { state in
            defer { state.started = nil }
            return state.started
        }
        started?.resume(returning: isReady)
        if !isReady { listener.cancel() }
    }

    /// Lê a primeira linha do pedido, responde com a página vazia e fecha.
    private func accept(_ connection: NWConnection) {
        let id = ObjectIdentifier(connection)
        let isStopped = state.withLock { state in
            if !state.isStopped { state.connections[id] = connection }
            return state.isStopped
        }
        guard !isStopped else {
            connection.cancel()
            return
        }
        connection.start(queue: queue)
        connection.receive(minimumIncompleteLength: 1, maximumLength: Self.maximumRequestLength) {
            [weak self] data, _, _, _ in
            connection.send(
                content: Self.response,
                completion: .contentProcessed { [weak self] _ in
                    connection.cancel()
                    self?.state.withLock { _ = $0.connections.removeValue(forKey: id) }
                })
            guard let self, let data, let url = self.returnedURL(from: data) else { return }
            self.deliver(url)
        }
    }

    /// O endereço completo do retorno, pela primeira linha do pedido: `GET /caminho?parâmetros HTTP/1.1`.
    private func returnedURL(from request: Data) -> URL? {
        guard let text = String(data: request.prefix(Self.maximumRequestLength), encoding: .utf8),
            let line = text.split(separator: "\r\n", maxSplits: 1).first
        else { return nil }
        let parts = line.split(separator: " ")
        guard parts.count == 3, parts[0] == "GET", parts[1].hasPrefix("/") else { return nil }
        return URL(string: "http://localhost:\(port)\(parts[1])")
    }

    private func deliver(_ url: URL) {
        let waiting = state.withLock { state -> CheckedContinuation<URL?, Never>? in
            guard !state.isStopped else { return nil }
            guard !state.waiting.isEmpty else {
                state.returns.append(url)
                return nil
            }
            return state.waiting.removeFirst()
        }
        waiting?.resume(returning: url)
    }
}
