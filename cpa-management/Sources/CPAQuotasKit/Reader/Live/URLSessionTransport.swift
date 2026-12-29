import Foundation

/// O transporte verdadeiro: os pedidos HTTP à API de gestão de cada pool, os da
/// leitura e os das ações com efeito, no endereço que as definições dão. Só o
/// ponto de entrada o cria; os testes trocam-no por um falso.
///
/// Não guarda nada em disco: sem cache, sem cookies e sem credenciais. Não segue
/// redirecionamentos, para a chave de gestão nunca ir para outro sítio, e não
/// passa por um proxy do sistema: os pools estão na rede privada. As definições
/// são lidas a cada pedido.
///
/// In HTTPS the certificate is validated by the system, with its trust settings:
/// there is no exception and no retry in HTTP.
public final class URLSessionTransport: ManagementTransport {
    private let settings: any PoolSettings
    private let session: URLSession
    private let onSecurityPolicyBlock: @Sendable (Pool) -> Void
    private let onUntrustedServer: @Sendable (Pool) -> Void

    /// - Parameters:
    ///   - settings: onde está cada pool.
    ///   - onSecurityPolicyBlock: chamado quando o macOS trava o pedido a um pool
    ///     por ser HTTP simples. Sem isto, essa falha lia-se como um pool desligado.
    ///   - onUntrustedServer: called when an HTTPS request fails because the secure
    ///     connection or the certificate was not accepted, for the same reason.
    public convenience init(
        settings: any PoolSettings,
        onSecurityPolicyBlock: @escaping @Sendable (Pool) -> Void = { _ in },
        onUntrustedServer: @escaping @Sendable (Pool) -> Void = { _ in }
    ) {
        self.init(
            settings: settings, protocolClasses: nil, onSecurityPolicyBlock: onSecurityPolicyBlock,
            onUntrustedServer: onUntrustedServer)
    }

    /// - Parameter protocolClasses: nos testes, quem fica com os pedidos no lugar da rede.
    init(
        settings: any PoolSettings,
        protocolClasses: [AnyClass]?,
        onSecurityPolicyBlock: @escaping @Sendable (Pool) -> Void,
        onUntrustedServer: @escaping @Sendable (Pool) -> Void = { _ in }
    ) {
        self.settings = settings
        self.onSecurityPolicyBlock = onSecurityPolicyBlock
        self.onUntrustedServer = onUntrustedServer
        let configuration = URLSessionConfiguration.ephemeral
        configuration.urlCache = nil
        configuration.httpCookieStorage = nil
        configuration.httpShouldSetCookies = false
        configuration.urlCredentialStorage = nil
        configuration.connectionProxyDictionary = [:]
        configuration.waitsForConnectivity = false
        configuration.tlsMinimumSupportedProtocolVersion = .TLSv12
        if let protocolClasses { configuration.protocolClasses = protocolClasses }
        session = URLSession(configuration: configuration, delegate: RedirectRefusal(), delegateQueue: nil)
    }

    deinit {
        session.invalidateAndCancel()
    }

    public func send(_ request: ManagementRequest) async throws(TransportFailure) -> ManagementResponse {
        // Um pool sem endereço nas definições não tem para onde pedir.
        guard let endpoint = settings.endpoints()[request.pool]?.url(path: request.path),
            let url = Self.adding(request.query, to: endpoint)
        else {
            throw .noConnection
        }
        var urlRequest = URLRequest(
            url: url, cachePolicy: .reloadIgnoringLocalAndRemoteCacheData, timeoutInterval: request.timeout)
        urlRequest.httpMethod = request.method.rawValue
        urlRequest.httpBody = request.body
        for (name, value) in request.headers { urlRequest.setValue(value, forHTTPHeaderField: name) }

        let answer: (body: Data, response: URLResponse)
        do {
            answer = try await session.data(for: urlRequest)
        } catch {
            throw failure(for: error, from: request.pool)
        }
        guard let response = answer.response as? HTTPURLResponse else { throw .noConnection }
        var headers: [String: String] = [:]
        for (name, value) in response.allHeaderFields {
            if let name = name as? String, let value = value as? String { headers[name] = value }
        }
        return ManagementResponse(status: response.statusCode, headers: headers, body: answer.body)
    }

    /// O endereço com os parâmetros do pedido. Um «+» vai codificado: num
    /// endereço, quem o recebe lê-o como um espaço.
    private static func adding(_ query: [URLQueryItem], to url: URL) -> URL? {
        guard !query.isEmpty else { return url }
        guard var components = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return nil }
        components.queryItems = query
        components.percentEncodedQuery = components.percentEncodedQuery?.replacing("+", with: "%2B")
        return components.url
    }

    /// Porque é que o pedido ficou sem resposta. O erro do sistema não sai daqui:
    /// traz o endereço do pool.
    private func failure(for error: any Error, from pool: Pool) -> TransportFailure {
        switch (error as? URLError)?.code {
        case .timedOut:
            return .timedOut
        case .cancelled:
            // Quem pediu já desistiu: foi o corte.
            return .timedOut
        case .appTransportSecurityRequiresSecureConnection:
            onSecurityPolicyBlock(pool)
            return .noConnection
        case .secureConnectionFailed, .serverCertificateUntrusted, .serverCertificateHasBadDate,
            .serverCertificateNotYetValid, .serverCertificateHasUnknownRoot:
            onUntrustedServer(pool)
            return .noConnection
        default:
            return .noConnection
        }
    }
}

/// Recusa todos os redirecionamentos: a resposta que os pede chega tal como veio.
private final class RedirectRefusal: NSObject, URLSessionTaskDelegate {
    func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest
    ) async -> URLRequest? {
        nil
    }
}
