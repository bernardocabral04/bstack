import Foundation
import Synchronization
import Testing

@testable import CPAQuotasKit

// O adaptador real do transporte, sem rede: os pedidos param num `URLProtocol`
// falso, que responde o que o teste lhe deu. Os endereços são fictícios.

@Suite("O adaptador do transporte HTTP", .serialized)
struct URLSessionTransportTests {
    private let request = ManagementRequest(
        pool: .work,
        method: .get,
        path: "/v8/management/credentials",
        headers: ["Authorization": "Bearer fake-key-work"],
        timeout: 5
    )

    private func transport(
        _ endpoints: [Pool: PoolEndpoint] = [.work: PoolEndpoint(address: "pool-work.test", port: 8318)!],
        onBlocked: @escaping @Sendable (Pool) -> Void = { _ in },
        onUntrusted: @escaping @Sendable (Pool) -> Void = { _ in }
    ) -> URLSessionTransport {
        URLSessionTransport(
            settings: FixedSettings(fixed: endpoints),
            protocolClasses: [StubProtocol.self],
            onSecurityPolicyBlock: onBlocked,
            onUntrustedServer: onUntrusted
        )
    }

    @Test("Pede ao endereço do pool, em HTTP simples, com os cabeçalhos do pedido")
    func asksThePoolsEndpoint() async throws {
        StubProtocol.answer(with: .response(status: 200, headers: ["X-CPA-VERSION": "8.1.27"], body: #"{"files": []}"#))

        let response = try await transport().send(request)

        let sent = try #require(StubProtocol.requests.last)
        #expect(sent.url?.absoluteString == "http://pool-work.test:8318/v8/management/credentials")
        #expect(sent.httpMethod == "GET")
        #expect(sent.value(forHTTPHeaderField: "Authorization") == "Bearer fake-key-work")
        #expect(sent.timeoutInterval == 5)
        #expect(response.status == 200)
        #expect(response.headers["X-CPA-VERSION"] == "8.1.27")
        #expect(String(decoding: response.body, as: UTF8.self) == #"{"files": []}"#)
    }

    @Test("Uma resposta de erro do pool chega tal como veio: quem a lê é o leitor")
    func anErrorStatusIsAnAnswer() async throws {
        StubProtocol.answer(with: .response(status: 401, headers: [:], body: "unauthorized"))

        let response = try await transport().send(request)

        #expect(response.status == 401)
    }

    @Test("Um pool sem endereço nas definições não tem ligação, e nada é pedido")
    func aPoolWithoutAnEndpointHasNoConnection() async {
        StubProtocol.answer(with: .response(status: 200, headers: [:], body: ""))
        let before = StubProtocol.requests.count

        await #expect(throws: TransportFailure.noConnection) {
            try await transport([:]).send(request)
        }
        #expect(StubProtocol.requests.count == before)
    }

    @Test("O tempo esgotado e a ligação recusada distinguem-se")
    func timeoutAndRefusalAreToldApart() async {
        StubProtocol.answer(with: .failure(.timedOut))
        await #expect(throws: TransportFailure.timedOut) { try await transport().send(request) }

        StubProtocol.answer(with: .failure(.cannotConnectToHost))
        await #expect(throws: TransportFailure.noConnection) { try await transport().send(request) }
    }

    @Test("Um pedido que o macOS trava por ser HTTP simples fica sem ligação, e diz-se de que pool")
    func aRequestBlockedByTheSystemSaysWhichPool() async {
        StubProtocol.answer(with: .failure(.appTransportSecurityRequiresSecureConnection))
        let blocked = Mutex<[Pool]>([])

        await #expect(throws: TransportFailure.noConnection) {
            try await transport(onBlocked: { pool in blocked.withLock { $0.append(pool) } }).send(request)
        }

        #expect(blocked.withLock { $0 } == [.work])
    }

    @Test("Um redirecionamento não se segue: a chave não vai para outro sítio")
    func aRedirectIsNotFollowed() async throws {
        StubProtocol.answer(with: .redirect(to: "http://elsewhere.test/v8/management/credentials"))
        let before = StubProtocol.requests.count

        let response = try await transport().send(request)

        #expect(response.status == 302)
        #expect(StubProtocol.requests.count == before + 1)
    }

    @Test("A pool in HTTPS is asked in HTTPS")
    func asksInHTTPS() async throws {
        StubProtocol.answer(with: .response(status: 200, headers: [:], body: "{}"))
        let secure = PoolEndpoint(address: "pool-work.test", port: 8443, scheme: .https)!

        _ = try await transport([.work: secure]).send(request)

        #expect(
            StubProtocol.requests.last?.url?.absoluteString == "https://pool-work.test:8443/v8/management/credentials")
    }

    @Test("A certificate that macOS refuses leaves the pool without an answer, says which one and is not retried", arguments: [
        URLError.Code.serverCertificateUntrusted, .serverCertificateHasBadDate, .serverCertificateNotYetValid,
        .serverCertificateHasUnknownRoot, .secureConnectionFailed,
    ])
    func aRefusedCertificateIsNotRetried(code: URLError.Code) async {
        StubProtocol.answer(with: .failure(code))
        let untrusted = Mutex<[Pool]>([])
        let secure = PoolEndpoint(address: "pool-work.test", port: 8443, scheme: .https)!
        let before = StubProtocol.requests.count

        await #expect(throws: TransportFailure.noConnection) {
            try await transport([.work: secure], onUntrusted: { pool in untrusted.withLock { $0.append(pool) } })
                .send(request)
        }

        #expect(untrusted.withLock { $0 } == [.work])
        #expect(StubProtocol.requests.count == before + 1)
    }
}

private struct FixedSettings: PoolSettings {
    let fixed: [Pool: PoolEndpoint]

    func endpoints() -> [Pool: PoolEndpoint] { fixed }
}

/// O que o `URLProtocol` falso responde.
private enum StubAnswer: Sendable {
    case response(status: Int, headers: [String: String], body: String)
    case failure(URLError.Code)
    case redirect(to: String)
}

/// Um `URLProtocol` que fica com todos os pedidos da sessão: nenhum chega à rede.
private final class StubProtocol: URLProtocol, @unchecked Sendable {
    private static let state = Mutex<(answer: StubAnswer?, requests: [URLRequest])>((nil, []))

    static var requests: [URLRequest] { state.withLock { $0.requests } }

    static func answer(with answer: StubAnswer) {
        state.withLock { $0.answer = answer }
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        let answer = Self.state.withLock { state in
            state.requests.append(request)
            return state.answer
        }
        guard let url = request.url else { return }
        switch answer {
        case .response(let status, let headers, let body):
            let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: "HTTP/1.1", headerFields: headers)!
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: Data(body.utf8))
            client?.urlProtocolDidFinishLoading(self)
        case .redirect(let location):
            let response = HTTPURLResponse(
                url: url, statusCode: 302, httpVersion: "HTTP/1.1", headerFields: ["Location": location])!
            client?.urlProtocol(self, wasRedirectedTo: URLRequest(url: URL(string: location)!), redirectResponse: response)
            // Recusado o redirecionamento, a resposta que o pedia é a resposta.
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocolDidFinishLoading(self)
        case .failure(let code):
            client?.urlProtocol(self, didFailWithError: URLError(code))
        case nil:
            client?.urlProtocol(self, didFailWithError: URLError(.cannotConnectToHost))
        }
    }

    override func stopLoading() {}
}
