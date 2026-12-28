import Foundation

/// A costura do transporte HTTP: os pedidos à API de gestão de um pool, os da
/// leitura e os das três ações com efeito.
///
/// O adaptador real sabe o endereço de cada pool; os testes trocam-no por um
/// falso. Quem corta o pedido ao fim de `timeout` é quem pede, o leitor ou o
/// condutor das ações: o transporte pode desistir mais cedo, e um pedido
/// cancelado já não interessa a ninguém.
public protocol ManagementTransport: Sendable {
    func send(_ request: ManagementRequest) async throws(TransportFailure) -> ManagementResponse
}

/// Um pedido à API de gestão de um pool.
public struct ManagementRequest: Hashable, Sendable {
    /// Os métodos que a leitura e as três ações com efeito usam.
    public enum Method: String, Hashable, Sendable {
        case get = "GET"
        case patch = "PATCH"
        case post = "POST"
        case delete = "DELETE"
    }

    public let pool: Pool
    public let method: Method
    /// O caminho no pool, a começar por `/v8/management`, sem parâmetros.
    public let path: String
    /// Os parâmetros do endereço. Podem levar o `name` de uma credencial: nunca
    /// se escrevem.
    public let query: [URLQueryItem]
    /// Os cabeçalhos do pedido. Levam a chave de gestão: nunca se escrevem.
    public let headers: [String: String]
    /// O corpo de um pedido de escrita. Leva o `name` de uma credencial: nunca
    /// se escreve.
    public let body: Data?
    /// O corte: os segundos ao fim dos quais quem pediu deixa de esperar.
    public let timeout: TimeInterval

    public init(
        pool: Pool,
        method: Method,
        path: String,
        query: [URLQueryItem] = [],
        headers: [String: String],
        body: Data? = nil,
        timeout: TimeInterval
    ) {
        self.pool = pool
        self.method = method
        self.path = path
        self.query = query
        self.headers = headers
        self.body = body
        self.timeout = timeout
    }
}

// O que um pedido escreve de si num texto não leva os cabeçalhos, que têm a
// chave, nem os parâmetros e o corpo, que têm o `name` de uma credencial.
extension ManagementRequest: CustomStringConvertible, CustomDebugStringConvertible, CustomReflectable {
    public var description: String { "\(method.rawValue) \(path) to \(pool.name)" }
    public var debugDescription: String { description }
    public var customMirror: Mirror { Mirror(self, children: [:], displayStyle: .struct) }
}

/// A resposta de um pool, tal como chegou.
public struct ManagementResponse: Sendable {
    public let status: Int
    public let headers: [String: String]
    public let body: Data

    public init(status: Int, headers: [String: String], body: Data) {
        self.status = status
        self.headers = headers
        self.body = body
    }
}

/// Um pedido que ficou sem resposta.
public enum TransportFailure: Error, Hashable, Sendable {
    /// Sem resposta dentro do corte.
    case timedOut
    /// Ligação recusada, ou sem rede até ao pool.
    case noConnection
}
