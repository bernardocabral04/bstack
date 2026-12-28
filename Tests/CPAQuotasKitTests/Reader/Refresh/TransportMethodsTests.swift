import Foundation
import Synchronization
import Testing

@testable import CPAQuotasKit

// A costura do transporte leva os pedidos das três ações com efeito: os quatro
// métodos, os parâmetros e o corpo. O adaptador real prova-se sem rede: os
// pedidos param num `URLProtocol` falso. Os endereços são fictícios.

@Suite("Os métodos da costura do transporte", .serialized)
struct TransportMethodsTests {
    private func transport() -> URLSessionTransport {
        URLSessionTransport(
            settings: OnePoolSettings(),
            protocolClasses: [RecordingProtocol.self],
            onSecurityPolicyBlock: { _ in }
        )
    }

    @Test(
        "A costura leva os quatro métodos das três ações, e o adaptador real envia o que se pede",
        arguments: [ManagementRequest.Method.get, .patch, .post, .delete])
    func theAdapterSendsTheMethod(method: ManagementRequest.Method) async throws {
        RecordingProtocol.reset()
        let request = ManagementRequest(
            pool: .work, method: method, path: "/v8/management/credentials/status", headers: [:], timeout: 5)

        _ = try await transport().send(request)

        #expect(RecordingProtocol.sent.last?.method == method.rawValue)
    }

    @Test("Um pedido de escrita leva o corpo tal como foi dado")
    func aWriteCarriesItsBody() async throws {
        RecordingProtocol.reset()
        let body = Data(#"{"disabled":true,"name":"claude-ana@example.com"}"#.utf8)
        let request = ManagementRequest(
            pool: .work, method: .patch, path: "/v8/management/credentials/status",
            headers: ["Content-Type": "application/json"], body: body, timeout: 5)

        _ = try await transport().send(request)

        let sent = try #require(RecordingProtocol.sent.last)
        #expect(sent.body == body)
        #expect(sent.contentType == "application/json")
        #expect(sent.url == "http://pool-work.test:8318/v8/management/credentials/status")
    }

    @Test("Os parâmetros vão no endereço, codificados")
    func theQueryGoesInTheAddress() async throws {
        RecordingProtocol.reset()
        let request = ManagementRequest(
            pool: .work, method: .get, path: "/v8/management/oauth/auth-url",
            query: [
                URLQueryItem(name: "provider", value: "claude"),
                URLQueryItem(name: "name", value: "claude ana+1@example.com"),
            ],
            headers: [:], timeout: 5)

        _ = try await transport().send(request)

        let sent = try #require(RecordingProtocol.sent.last)
        let components = try #require(URLComponents(string: sent.url))
        #expect(components.path == "/v8/management/oauth/auth-url")
        #expect(
            components.queryItems == [
                URLQueryItem(name: "provider", value: "claude"),
                URLQueryItem(name: "name", value: "claude ana+1@example.com"),
            ])
        // O «+» não pode chegar ao pool como um espaço.
        #expect(!sent.url.contains("+"))
    }

    @Test("Um pedido sem parâmetros e sem corpo fica como era")
    func aPlainRequestIsUnchanged() async throws {
        RecordingProtocol.reset()
        let request = ManagementRequest(
            pool: .work, method: .get, path: "/v8/management/credentials", headers: [:], timeout: 5)

        _ = try await transport().send(request)

        let sent = try #require(RecordingProtocol.sent.last)
        #expect(sent.url == "http://pool-work.test:8318/v8/management/credentials")
        #expect(sent.body == nil)
    }

    @Test("O que um pedido escreve de si não leva o corpo nem os parâmetros: têm o `name`")
    func aRequestDoesNotPrintItsBodyOrQuery() {
        let request = ManagementRequest(
            pool: .work, method: .patch, path: "/v8/management/credentials/status",
            query: [URLQueryItem(name: "name", value: "claude-ana@example.com")],
            headers: ["Authorization": "Bearer fake-key-work"],
            body: Data(#"{"name":"claude-ana@example.com"}"#.utf8), timeout: 5)

        let written = "\(request) \(String(reflecting: request))"

        #expect(written.contains("PATCH /v8/management/credentials/status to Work"))
        #expect(!written.contains("ana@example.com"))
        #expect(!written.contains("fake-key"))
    }
}

private struct OnePoolSettings: PoolSettings {
    func endpoints() -> [Pool: PoolEndpoint] {
        [.work: PoolEndpoint(address: "pool-work.test", port: 8318)!]
    }
}

/// Fica com os pedidos no lugar da rede, guarda-os e responde 200.
private final class RecordingProtocol: URLProtocol, @unchecked Sendable {
    struct Sent {
        let method: String?
        let url: String
        let body: Data?
        let contentType: String?
    }

    private static let recorded = Mutex<[Sent]>([])

    static var sent: [Sent] { recorded.withLock { $0 } }

    static func reset() {
        recorded.withLock { $0 = [] }
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        Self.recorded.withLock {
            $0.append(
                Sent(
                    method: request.httpMethod,
                    url: request.url?.absoluteString ?? "",
                    body: Self.body(of: request),
                    contentType: request.value(forHTTPHeaderField: "Content-Type")))
        }
        let response = HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: "HTTP/1.1", headerFields: [:])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data())
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}

    /// O corpo chega a um `URLProtocol` como fluxo, e não em `httpBody`.
    private static func body(of request: URLRequest) -> Data? {
        if let body = request.httpBody { return body }
        guard let stream = request.httpBodyStream else { return nil }
        stream.open()
        defer { stream.close() }
        var data = Data()
        var buffer = [UInt8](repeating: 0, count: 4096)
        while stream.hasBytesAvailable {
            let count = stream.read(&buffer, maxLength: buffer.count)
            guard count > 0 else { break }
            data.append(buffer, count: count)
        }
        return data
    }
}
