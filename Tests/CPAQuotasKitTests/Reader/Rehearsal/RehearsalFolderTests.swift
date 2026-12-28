import Foundation
import Synchronization
import Testing

@testable import CPAQuotasKit

// O que o modo `--rehearsal` decide (ADR 0016): a pasta que faz de pasta da
// app, as chaves fictícias que vêm dela em vez do Keychain, e a recusa de um
// endereço que não seja `127.0.0.1`. Nenhum teste abre uma porta: o transporte
// verdadeiro corre aqui sobre um protocolo que fica com os pedidos.

@Suite("O ensaio: a pasta, as chaves e o endereço")
struct RehearsalFolderTests {
    /// As definições que o servidor de gestão falso escreve: três portas em
    /// `127.0.0.1` e uma chave fictícia por pool.
    private static let serverSettings = """
        {
          "personal": {"address": "127.0.0.1", "port": 18317, "key": "rehearsal-personal"},
          "work": {"address": "127.0.0.1", "port": 18318, "key": "rehearsal-work"},
          "studio": {"address": "127.0.0.1", "port": 18319, "key": "rehearsal-studio"}
        }
        """

    @Test("a pasta do ensaio faz de pasta da app, e a pasta verdadeira não entra")
    func theRehearsalFolderStandsForTheAppFolder() throws {
        let folder = try TemporaryAppFolder()

        let rehearsal = Rehearsal(folder: folder.appFolder.url)

        #expect(rehearsal.appFolder == folder.appFolder)
        #expect(rehearsal.appFolder.settingsFile.path == folder.appFolder.url.path + "/settings.json")
        #expect(!rehearsal.appFolder.url.path.contains("Library/Application Support"))
    }

    @Test("uma pasta dada pelo caminho relativo fica a partir da pasta onde a app arrancou")
    func aRelativeFolderIsResolvedFromTheCurrentFolder() {
        let rehearsal = Rehearsal(
            path: "local/rehearsal", from: URL(filePath: "/Users/ana/cpa-menu-bar", directoryHint: .isDirectory))

        #expect(rehearsal.appFolder.url.path == "/Users/ana/cpa-menu-bar/local/rehearsal")
    }

    @Test("lê das definições da pasta do ensaio a porta de cada pool, em 127.0.0.1")
    func readsEachPoolsPortFromTheRehearsalSettings() throws {
        let folder = try TemporaryAppFolder()
        try folder.writeSettings(Self.serverSettings)

        let endpoints = Rehearsal(folder: folder.appFolder.url).settings.endpoints()

        #expect(endpoints[.personal] == PoolEndpoint(address: "127.0.0.1", port: 18317))
        #expect(endpoints[.work] == PoolEndpoint(address: "127.0.0.1", port: 18318))
        #expect(endpoints[.studio] == PoolEndpoint(address: "127.0.0.1", port: 18319))
    }

    @Test(
        "recusa um endereço que não seja 127.0.0.1: esse pool fica sem endereço e os outros leem-se",
        arguments: ["192.0.2.10", "pool-personal.test", "localhost", "127.0.0.2", "::1", "0.0.0.0"])
    func refusesAnyAddressOtherThanLoopback(address: String) throws {
        let folder = try TemporaryAppFolder()
        try folder.writeSettings(
            """
            {
              "personal": {"address": "\(address)", "port": 18317, "key": "rehearsal-personal"},
              "work": {"address": "127.0.0.1", "port": 18318, "key": "rehearsal-work"}
            }
            """)

        let endpoints = Rehearsal(folder: folder.appFolder.url).settings.endpoints()

        #expect(endpoints == [.work: PoolEndpoint(address: "127.0.0.1", port: 18318)])
    }

    @Test("um pool com outro endereço não recebe nenhum pedido: o transporte verdadeiro não tem para onde ir")
    func aPoolWithAnotherAddressGetsNoRequest() async throws {
        let folder = try TemporaryAppFolder()
        try folder.writeSettings(
            """
            {
              "personal": {"address": "192.0.2.10", "port": 28317, "key": "rehearsal-personal"},
              "work": {"address": "127.0.0.1", "port": 28318, "key": "rehearsal-work"}
            }
            """)
        let rehearsal = Rehearsal(folder: folder.appFolder.url)
        let transport = URLSessionTransport(
            settings: rehearsal.settings, protocolClasses: [RecordingProtocol.self], onSecurityPolicyBlock: { _ in })
        let reader = ManagementReader(transport: transport, keychain: rehearsal.keychain)

        let refresh = await reader.refresh(at: Date(timeIntervalSince1970: 1_797_443_880))

        let hosts = RecordingProtocol.requests(toPorts: [28317, 28318]).compactMap { $0.url?.host() }
        #expect(!hosts.contains("192.0.2.10"))
        #expect(hosts == ["127.0.0.1"])
        #expect(refresh.reads[.personal]?.status == .unreachable)
    }

    @Test("as chaves vêm do ficheiro de definições da pasta do ensaio, nunca do Keychain")
    func theKeysComeFromTheRehearsalSettings() throws {
        let folder = try TemporaryAppFolder()
        try folder.writeSettings(Self.serverSettings)

        let keys = Rehearsal(folder: folder.appFolder.url).keychain.managementKeys()

        #expect(
            keys == [
                .personal: ManagementKey("rehearsal-personal"), .work: ManagementKey("rehearsal-work"),
                .studio: ManagementKey("rehearsal-studio"),
            ])
    }

    @Test("cada leitura leva ao pool a chave fictícia da pasta do ensaio")
    func eachReadCarriesTheFictitiousKey() async throws {
        let folder = try TemporaryAppFolder()
        try folder.writeSettings(Self.serverSettings)
        let rehearsal = Rehearsal(folder: folder.appFolder.url)
        let transport = URLSessionTransport(
            settings: rehearsal.settings, protocolClasses: [RecordingProtocol.self], onSecurityPolicyBlock: { _ in })
        let reader = ManagementReader(transport: transport, keychain: rehearsal.keychain)

        _ = await reader.refresh(at: Date(timeIntervalSince1970: 1_797_443_880))

        let sent = RecordingProtocol.requests(toPorts: [18317, 18318, 18319])
            .map { "\($0.url?.port ?? 0) \($0.value(forHTTPHeaderField: "Authorization") ?? "-")" }
            .sorted()
        #expect(
            sent == [
                "18317 Bearer rehearsal-personal", "18318 Bearer rehearsal-work",
                "18319 Bearer rehearsal-studio",
            ])
    }

    @Test("um pool sem chave nas definições do ensaio fica sem chave, e não se procura outra")
    func aPoolWithoutAKeyHasNone() throws {
        let folder = try TemporaryAppFolder()
        try folder.writeSettings(
            """
            {
              "personal": {"address": "127.0.0.1", "port": 18317},
              "work": {"address": "127.0.0.1", "port": 18318, "key": ""},
              "studio": {"address": "127.0.0.1", "port": 18319, "key": "rehearsal-studio"}
            }
            """)

        let keys = Rehearsal(folder: folder.appFolder.url).keychain.managementKeys()

        #expect(keys == [.studio: ManagementKey("rehearsal-studio")])
    }

    @Test("sem ficheiro de definições, nenhum pool tem endereço nem chave")
    func withoutSettingsNothingIsRead() throws {
        let folder = try TemporaryAppFolder()

        let rehearsal = Rehearsal(folder: folder.appFolder.url)

        #expect(rehearsal.settings.endpoints().isEmpty)
        #expect(rehearsal.keychain.managementKeys().isEmpty)
    }
}

/// Fica com os pedidos do transporte verdadeiro, sem rede: cada pedido recebe
/// uma listagem vazia. Os testes correm em paralelo: cada um lê só os pedidos
/// às portas que só ele usa.
private final class RecordingProtocol: URLProtocol, @unchecked Sendable {
    private static let recorded = Mutex<[URLRequest]>([])

    static func requests(toPorts ports: Set<Int>) -> [URLRequest] {
        recorded.withLock { $0 }.filter { ports.contains($0.url?.port ?? 0) }
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        Self.recorded.withLock { $0.append(request) }
        let response = HTTPURLResponse(
            url: request.url!, statusCode: 200, httpVersion: "HTTP/1.1",
            headerFields: ["Content-Type": "application/json", "X-CPA-VERSION": "8.1.27"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(#"{"files": []}"#.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}
