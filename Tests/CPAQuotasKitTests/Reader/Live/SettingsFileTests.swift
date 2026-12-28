import Foundation
import Testing

@testable import CPAQuotasKit

@Suite("O ficheiro de definições")
struct SettingsFileTests {
    @Test("A pasta da app fica em Application Support, e as definições dentro dela")
    func theAppFolderIsInApplicationSupport() {
        let folder = AppFolder.inLibrary(of: URL(filePath: "/Users/ana", directoryHint: .isDirectory))

        #expect(folder.url.path == "/Users/ana/Library/Application Support/CPA Management v3 Quotas")
        #expect(folder.settingsFile.path == "/Users/ana/Library/Application Support/CPA Management v3 Quotas/settings.json")
    }

    @Test("Lê o endereço e a porta de cada pool")
    func readsEachPoolsAddressAndPort() throws {
        let folder = try TemporaryAppFolder()
        try folder.writeSettings(
            """
            {
              "personal": {"address": "192.0.2.10", "port": 8317},
              "work": {"address": "pool-work.test", "port": 8318},
              "studio": {"address": "192.0.2.12", "port": 8319}
            }
            """)

        let endpoints = SettingsFile(folder: folder.appFolder).endpoints()

        #expect(endpoints[.personal] == PoolEndpoint(address: "192.0.2.10", port: 8317))
        #expect(endpoints[.work] == PoolEndpoint(address: "pool-work.test", port: 8318))
        #expect(endpoints[.studio] == PoolEndpoint(address: "192.0.2.12", port: 8319))
    }

    @Test("Um pool que não vem nas definições fica sem endereço, e os outros leem-se")
    func aMissingPoolHasNoEndpoint() throws {
        let folder = try TemporaryAppFolder()
        try folder.writeSettings(#"{"work": {"address": "192.0.2.11", "port": 8318}}"#)

        let endpoints = SettingsFile(folder: folder.appFolder).endpoints()

        #expect(endpoints == [.work: PoolEndpoint(address: "192.0.2.11", port: 8318)])
    }

    @Test(
        "Uma entrada que não é um endereço e uma porta perde só o seu pool",
        arguments: [
            #"{"address": "", "port": 8317}"#,
            #"{"address": "192.0.2.10"}"#,
            #"{"address": "192.0.2.10", "port": 0}"#,
            #"{"address": "192.0.2.10", "port": 70000}"#,
            #"{"address": "192.0.2.10", "port": "8317"}"#,
            #"{"address": "192.0.2.10/admin", "port": 8317}"#,
            #"{"address": "ana@192.0.2.10", "port": 8317}"#,
            #"{"address": "http://192.0.2.10", "port": 8317}"#,
            #"{"address": "192.0.2.10 ", "port": 8317}"#,
            #"{"address": "192.0.2.10:8317", "port": 8317}"#,
            #""192.0.2.10:8317""#,
        ])
    func anEntryOfAnotherShapeLosesOnlyItsPool(entry: String) throws {
        let folder = try TemporaryAppFolder()
        try folder.writeSettings(#"{"personal": \#(entry), "work": {"address": "192.0.2.11", "port": 8318}}"#)

        let endpoints = SettingsFile(folder: folder.appFolder).endpoints()

        #expect(endpoints == [.work: PoolEndpoint(address: "192.0.2.11", port: 8318)])
    }

    @Test("Sem ficheiro, ou com um que não se lê, nenhum pool tem endereço")
    func withoutAReadableFileNoPoolHasAnEndpoint() throws {
        let folder = try TemporaryAppFolder()
        #expect(SettingsFile(folder: folder.appFolder).endpoints().isEmpty)

        try folder.writeSettings("not json")
        #expect(SettingsFile(folder: folder.appFolder).endpoints().isEmpty)
    }

    @Test("O ficheiro é lido de cada vez: o script das chaves pode mudá-lo com a app a correr")
    func theFileIsReadEveryTime() throws {
        let folder = try TemporaryAppFolder()
        let settings = SettingsFile(folder: folder.appFolder)
        try folder.writeSettings(#"{"work": {"address": "192.0.2.11", "port": 8318}}"#)
        #expect(settings.endpoints()[.work]?.port == 8318)

        try folder.writeSettings(#"{"work": {"address": "192.0.2.11", "port": 9000}}"#)

        #expect(settings.endpoints()[.work]?.port == 9000)
    }

    @Test("O URL de um pedido junta o endereço, a porta e o caminho, em HTTP simples")
    func theRequestURLJoinsAddressPortAndPath() throws {
        let named = try #require(PoolEndpoint(address: "pool-work.test", port: 8318))
        let ipv6 = try #require(PoolEndpoint(address: "fd00::12", port: 8319))

        #expect(named.url(path: "/v8/management/credentials")?.absoluteString
            == "http://pool-work.test:8318/v8/management/credentials")
        #expect(ipv6.url(path: "/v8/management/credentials")?.absoluteString
            == "http://[fd00::12]:8319/v8/management/credentials")
    }

    @Test("The pools come by order and then by name, and those without a valid order come last")
    func poolsFollowTheirOrder() throws {
        let folder = try TemporaryAppFolder()
        try folder.writeSettings(
            """
            {
              "archive": {"address": "192.0.2.10", "port": 8317},
              "zeta": {"address": "192.0.2.11", "port": 443, "scheme": "https", "order": 0},
              "client-a": {"address": "192.0.2.12", "port": 443, "scheme": "https", "order": 2},
              "beta": {"address": "192.0.2.13", "port": 80, "scheme": "http", "order": 2},
              "alpha": {"address": "192.0.2.14", "port": 80, "order": -1}
            }
            """)

        let pools = try SettingsFile(folder: folder.appFolder).pools()

        #expect(pools.map(\.id) == ["zeta", "beta", "client-a", "alpha", "archive"])
    }

    @Test("A legacy file keeps the order its pools always had")
    func legacyOrder() throws {
        let folder = try TemporaryAppFolder()
        try folder.writeSettings(
            """
            {
              "studio": {"address": "192.0.2.12", "port": 8319},
              "work": {"address": "192.0.2.11", "port": 8318},
              "personal": {"address": "192.0.2.10", "port": 8317}
            }
            """)

        #expect(try SettingsFile(folder: folder.appFolder).pools() == [.personal, .work, .studio])
    }

    @Test("Reads the scheme, and an entry without one is plain HTTP")
    func readsTheScheme() throws {
        let folder = try TemporaryAppFolder()
        try folder.writeSettings(
            """
            {
              "client-a": {"address": "client-a.test", "port": 443, "scheme": "https", "order": 0},
              "lab": {"address": "lab.test", "port": 8317, "scheme": "http", "order": 1},
              "work": {"address": "work.test", "port": 8318}
            }
            """)

        let urls = SettingsFile(folder: folder.appFolder).endpoints().values
            .compactMap { $0.url(path: "/x")?.absoluteString }.sorted()

        #expect(urls == ["http://lab.test:8317/x", "http://work.test:8318/x", "https://client-a.test:443/x"])
    }

    @Test("A scheme that is not known keeps the pool without an endpoint, and never means HTTP", arguments: [
        #""ftp""#, #""HTTPS""#, #""""#, "null", "1",
    ])
    func anUnknownSchemeIsNotHTTP(scheme: String) throws {
        let folder = try TemporaryAppFolder()
        try folder.writeSettings(#"{"work": {"address": "work.test", "port": 443, "scheme": \#(scheme), "order": 0}}"#)
        let settings = SettingsFile(folder: folder.appFolder)

        #expect(settings.endpoints().isEmpty)
        #expect(try settings.pools() == [.work])
    }

    @Test("A name that is not a pool name closes the whole file", arguments: ["Work", "../work", "2lab", ""])
    func anInvalidNameClosesTheFile(name: String) throws {
        let folder = try TemporaryAppFolder()
        try folder.writeSettings(
            #"{"\#(name)": {"address": "192.0.2.10", "port": 1}, "work": {"address": "192.0.2.11", "port": 8318}}"#)
        let settings = SettingsFile(folder: folder.appFolder)

        #expect(settings.endpoints().isEmpty)
        #expect(throws: PoolSettingsError.invalidPoolName) { try settings.pools() }
    }

    @Test("A missing file, an unreadable one and one without pools are told apart")
    func filesWithoutPools() throws {
        let folder = try TemporaryAppFolder()
        let settings = SettingsFile(folder: folder.appFolder)
        #expect(throws: PoolSettingsError.missing) { try settings.pools() }
        try folder.writeSettings("[]")
        #expect(throws: PoolSettingsError.unreadable) { try settings.pools() }
        try folder.writeSettings("{}")
        #expect(try settings.pools() == [])
    }
}

/// Uma pasta temporária que faz de pasta da app num teste. Apaga-se no fim.
final class TemporaryAppFolder: Sendable {
    let appFolder: AppFolder

    init() throws {
        let url = FileManager.default.temporaryDirectory
            .appending(path: "cpa-quotas-tests-\(UUID().uuidString)", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        appFolder = AppFolder(url)
    }

    deinit {
        try? FileManager.default.removeItem(at: appFolder.url)
    }

    func writeSettings(_ text: String) throws {
        try Data(text.utf8).write(to: appFolder.settingsFile)
    }
}
