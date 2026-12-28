import CPAQuotasKit
import Foundation
import Testing

@testable import CPAQuotas

// O que o ponto de entrada decide em cada modo: a pasta da app, onde fica a
// memória dos avisos, as marcas dos dados fictícios e se as ações correm. No
// ensaio a pasta do ensaio faz de pasta da app, a memória é um ficheiro nela, e
// as marcas não dependem da memória (ADR 0016).

@Suite("Ponto de entrada: a pasta, a memória e as marcas de cada modo")
struct RehearsalModeTests {
    private static let home = URL(filePath: "/Users/ana", directoryHint: .isDirectory)
    private static let current = URL(filePath: "/Users/ana/cpa-menu-bar", directoryHint: .isDirectory)
    private static let library = "/Users/ana/Library/Application Support/CPA Management v3 Quotas"

    private func mode(_ arguments: [String]) throws -> LaunchMode {
        try LaunchMode(try LaunchArguments(arguments), home: Self.home, currentFolder: Self.current)
    }

    @Test("no ensaio, a pasta do ensaio faz de pasta da app e guarda a memória dos avisos, com as marcas e as ações")
    func theRehearsalFolderHoldsTheMemoryWithTheMarks() throws {
        let mode = try mode(["--rehearsal", "local/rehearsal"])

        #expect(mode.appFolder.url.path == "/Users/ana/cpa-menu-bar/local/rehearsal")
        #expect(mode.memoryFolder?.url.path == "/Users/ana/cpa-menu-bar/local/rehearsal")
        #expect(mode.showsSampleMarks)
        #expect(mode.actionsRun)
    }

    @Test("no ensaio, a pasta da app em ~/Library não entra em nada")
    func theRehearsalNeverUsesTheLibraryFolder() throws {
        let mode = try mode(["--rehearsal", "/tmp/rehearsal"])

        // `/tmp` é um atalho: a pasta usada é a verdadeira, a mesma que se conferiu.
        #expect(mode.appFolder.url.path == "/private/tmp/rehearsal")
        #expect(mode.memoryFolder?.url.path == "/private/tmp/rehearsal")
        #expect(!mode.appFolder.url.path.hasPrefix(Self.library))
    }

    @Test("com --fixture a memória fica só em memória, com as marcas e sem ações")
    func withAFixtureTheMemoryStaysInMemory() throws {
        let mode = try mode(["--fixture", "sample.json"])

        #expect(mode.memoryFolder == nil)
        #expect(mode.showsSampleMarks)
        #expect(!mode.actionsRun)
    }

    @Test("sem argumentos, a pasta da app em ~/Library guarda a memória, sem marcas")
    func withoutArgumentsTheLibraryFolderHoldsTheMemory() throws {
        let mode = try mode([])

        #expect(mode.appFolder.url.path == Self.library)
        #expect(mode.memoryFolder?.url.path == Self.library)
        #expect(!mode.showsSampleMarks)
        #expect(mode.actionsRun)
    }
}

/// A recusa de uma pasta do ensaio que seja a pasta da app verdadeira, ou que
/// fique dentro dela: o ensaio não pode chegar ao que a app guardou neste Mac.
/// A pasta pessoal é sempre uma pasta temporária, com uma pasta da app falsa:
/// nenhum teste aponta para a `~/Library` verdadeira.
@Suite("Ponto de entrada: o ensaio recusa a pasta da app")
struct RehearsalFolderRefusalTests {
    /// Uma pasta pessoal falsa, com a pasta da app já criada. Apaga-se no fim.
    private final class FakeHome {
        let url: URL
        let appFolder: URL

        init(createAppFolder: Bool = true) throws {
            // O caminho verdadeiro da pasta temporária (`/var` é um atalho para
            // `/private/var`): os atalhos dos testes são os que eles criam.
            let real = realpath(FileManager.default.temporaryDirectory.path, nil)
            defer { free(real) }
            let temporary = URL(filePath: real.map { String(cString: $0) } ?? "/tmp", directoryHint: .isDirectory)
            url = temporary.appending(path: "cpa-quotas-home-\(UUID().uuidString)", directoryHint: .isDirectory)
            appFolder = url.appending(path: "Library/Application Support/CPA Management v3 Quotas", directoryHint: .isDirectory)
            try FileManager.default.createDirectory(
                at: createAppFolder ? appFolder : url, withIntermediateDirectories: true)
        }

        /// Um atalho, criado na pasta pessoal falsa, para o destino dado.
        func link(_ name: String, to destination: URL) throws -> URL {
            let link = url.appending(path: name)
            try FileManager.default.createSymbolicLink(at: link, withDestinationURL: destination)
            return link
        }

        deinit {
            try? FileManager.default.removeItem(at: url)
        }

        func mode(_ path: String, from current: URL? = nil) throws -> LaunchMode {
            try LaunchMode(try LaunchArguments(["--rehearsal", path]), home: url, currentFolder: current ?? url)
        }
    }

    @Test("recusa a pasta da app, dada pelo caminho completo")
    func refusesTheAppFolder() throws {
        let home = try FakeHome()

        #expect(throws: LaunchModeError.rehearsalInAppFolder) { try home.mode(home.appFolder.path) }
    }

    @Test("recusa uma pasta dentro da pasta da app, mesmo que ainda não exista")
    func refusesAFolderInsideTheAppFolder() throws {
        let home = try FakeHome()

        #expect(throws: LaunchModeError.rehearsalInAppFolder) { try home.mode(home.appFolder.path + "/rehearsal") }
    }

    @Test("recusa a pasta da app da Fleet, ou uma pasta dentro dela, exista ou não")
    func refusesTheFleetAppFolder() throws {
        let home = try FakeHome()
        let fleet = home.appFolder.deletingLastPathComponent().appending(path: "CPA Quotas")

        #expect(throws: LaunchModeError.rehearsalInAppFolder) { try home.mode(fleet.path) }
        try FileManager.default.createDirectory(at: fleet, withIntermediateDirectories: true)
        #expect(throws: LaunchModeError.rehearsalInAppFolder) { try home.mode(fleet.path) }
        #expect(throws: LaunchModeError.rehearsalInAppFolder) { try home.mode(fleet.path + "/rehearsal") }
    }

    @Test("recusa um atalho que leve à pasta da app, ou a uma pasta dentro dela")
    func refusesASymlinkToTheAppFolder() throws {
        let home = try FakeHome()
        let link = home.url.appending(path: "rehearsal-link")
        try FileManager.default.createSymbolicLink(at: link, withDestinationURL: home.appFolder)

        #expect(throws: LaunchModeError.rehearsalInAppFolder) { try home.mode(link.path) }
        #expect(throws: LaunchModeError.rehearsalInAppFolder) { try home.mode(link.path + "/inside") }
    }

    @Test("recusa um caminho relativo que chegue à pasta da app")
    func refusesARelativePathToTheAppFolder() throws {
        let home = try FakeHome()
        let library = home.url.appending(path: "Library", directoryHint: .isDirectory)

        #expect(throws: LaunchModeError.rehearsalInAppFolder) {
            try home.mode("Application Support/CPA Management v3 Quotas", from: library)
        }
        #expect(throws: LaunchModeError.rehearsalInAppFolder) {
            try home.mode("../Library/./Application Support/CPA Management v3 Quotas/x/..", from: library)
        }
    }

    @Test("recusa a pasta da app escrita com outras maiúsculas: o disco do Mac não as distingue")
    func refusesTheAppFolderInAnotherCase() throws {
        let home = try FakeHome()

        #expect(throws: LaunchModeError.rehearsalInAppFolder) {
            try home.mode(home.url.path + "/library/application support/cpa management v3 quotas")
        }
    }

    @Test("aceita uma pasta ao lado da pasta da app, mesmo com um nome que começa da mesma forma")
    func acceptsAFolderBesideTheAppFolder() throws {
        let home = try FakeHome()

        let beside = try home.mode(home.appFolder.path + " rehearsal")
        let local = try home.mode("cpa-menu-bar/local/rehearsal")

        #expect(beside.appFolder.url.path == home.appFolder.path + " rehearsal")
        #expect(local.appFolder.url.path == home.url.path + "/cpa-menu-bar/local/rehearsal")
    }

    @Test("recusa um atalho seguido de «..» que, no disco, chega à pasta da app")
    func refusesALinkFollowedByParentThatReachesTheAppFolder() throws {
        let home = try FakeHome()
        // `inside` está em Application Support: «inside/..» é Application Support
        // no disco, embora o texto do caminho diga outra coisa.
        let applicationSupport = home.appFolder.deletingLastPathComponent()
        let other = applicationSupport.appending(path: "Other", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: other, withIntermediateDirectories: true)
        let elsewhere = home.url.appending(path: "elsewhere", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: elsewhere, withIntermediateDirectories: true)
        _ = try FileManager.default.createSymbolicLink(
            at: elsewhere.appending(path: "inside"), withDestinationURL: other)

        #expect(throws: LaunchModeError.rehearsalInAppFolder) {
            try home.mode(elsewhere.path + "/inside/../CPA Management v3 Quotas")
        }
        #expect(throws: LaunchModeError.rehearsalInAppFolder) {
            try home.mode("elsewhere/inside/../CPA Management v3 Quotas/x")
        }
    }

    @Test("recusa outro caminho para a mesma pasta: a pasta pessoal dada por um atalho, e o ensaio pelo caminho verdadeiro")
    func refusesAnotherPathToTheSameFolder() throws {
        let home = try FakeHome()
        let alias = try home.link("home-alias", to: home.url)
        let throughAlias = alias.appending(path: "Library/Application Support/CPA Management v3 Quotas", directoryHint: .isDirectory)

        // A pasta da app conhecida por um caminho, o ensaio dado por outro.
        #expect(throws: LaunchModeError.rehearsalInAppFolder) {
            try LaunchMode(
                try LaunchArguments(["--rehearsal", home.appFolder.path + "/x"]), home: alias, currentFolder: home.url)
        }
        #expect(throws: LaunchModeError.rehearsalInAppFolder) { try home.mode(throughAlias.path) }
    }

    @Test("recusa a pasta da app pelo atalho do sistema /System/Volumes/Data, que não é um atalho comum")
    func refusesTheAppFolderThroughTheDataVolumeFirmlink() throws {
        let home = try FakeHome()
        // A pasta temporária fica em `/private`, que o macOS liga a
        // `/System/Volumes/Data/private`: dois caminhos, a mesma pasta.
        let throughData = "/System/Volumes/Data" + home.appFolder.path
        try #require(FileManager.default.fileExists(atPath: throughData), "Este Mac não tem o volume de dados")

        #expect(throws: LaunchModeError.rehearsalInAppFolder) { try home.mode(throughData) }
        #expect(throws: LaunchModeError.rehearsalInAppFolder) { try home.mode(throughData + "/x") }
    }

    @Test("compara a identidade da pasta, e não o texto do caminho")
    func comparesTheFolderIdentity() throws {
        let home = try FakeHome()
        let rehearsal = Rehearsal(folder: home.appFolder.appending(path: "x"))
        let sameFolderOtherText = AppFolder(
            URL(filePath: home.url.path + "/LIBRARY/application SUPPORT/cpa management v3 QUOTAS", directoryHint: .isDirectory))
        let siblingFolder = AppFolder(home.url.appending(path: "Library", directoryHint: .isDirectory))

        #expect(rehearsal.isInside(sameFolderOtherText))
        #expect(rehearsal.isInside(siblingFolder))
        #expect(!Rehearsal(folder: home.url.appending(path: "elsewhere")).isInside(AppFolder(home.appFolder)))
    }

    @Test("com a pasta da app ainda por criar, recusa o caminho que a vai criar, e um atalho pendente para ela")
    func refusesTheAppFolderBeforeItExists() throws {
        let home = try FakeHome(createAppFolder: false)
        let dangling = try home.link("dangling", to: home.appFolder)

        #expect(throws: LaunchModeError.rehearsalInAppFolder) { try home.mode(home.appFolder.path + "/x") }
        #expect(throws: LaunchModeError.rehearsalInAppFolder) { try home.mode(dangling.path) }
        let beside = try home.mode(home.url.path + "/Library/Application Support/CPA Management v3 Quotas rehearsal")
        #expect(beside.appFolder.url.lastPathComponent == "CPA Management v3 Quotas rehearsal")
    }

    @Test(
        "com a pasta da app ainda por criar, recusa um nome que o disco do Mac confunde com o dela, como o «ſ» por «s»",
        arguments: [
            "Library/Application Support/CPA Management v3 Quotaſ", "Library/Application Support/CPA Management v3 Quotaſ/x",
            "Library/Application ſupport/CPA Management v3 Quotas", "Library/Application ſupport/CPA Management v3 Quotas/x",
            "LIBRARY/APPLICATION SUPPORT/CPA MANAGEMENT v3 QUOTAſ",
        ])
    func refusesANameTheDiskFoldsToTheAppFolder(path: String) throws {
        let home = try FakeHome(createAppFolder: false)

        #expect(throws: LaunchModeError.rehearsalInAppFolder) { try home.mode(home.url.path + "/" + path) }
    }

    @Test("com a pasta de cima já criada e a da app por criar, recusa «CPA Management v3 Quotaſ» e aceita «CPA Management v3 Quotas rehearsal»")
    func refusesTheLongSWhenOnlyTheAppFolderIsMissing() throws {
        let home = try FakeHome(createAppFolder: false)
        let applicationSupport = home.appFolder.deletingLastPathComponent()
        try FileManager.default.createDirectory(at: applicationSupport, withIntermediateDirectories: true)

        #expect(throws: LaunchModeError.rehearsalInAppFolder) { try home.mode(applicationSupport.path + "/CPA Management v3 Quotaſ") }
        #expect(throws: LaunchModeError.rehearsalInAppFolder) {
            try home.mode(applicationSupport.path + "/CPA Management v3 Quotaſ/x")
        }
        let beside = try home.mode(applicationSupport.path + "/CPA Management v3 Quotas rehearsal")
        #expect(beside.appFolder.url.path == applicationSupport.path + "/CPA Management v3 Quotas rehearsal")
    }

    @Test("recusa um ciclo de atalhos: o disco nunca chega a uma pasta")
    func refusesALoopOfLinks() throws {
        let home = try FakeHome()
        let loopA = home.url.appending(path: "loopA")
        _ = try home.link("loopB", to: loopA)
        _ = try home.link("loopA", to: home.url.appending(path: "loopB"))

        #expect(throws: LaunchModeError.rehearsalUnreadable) { try home.mode(loopA.path) }
        #expect(throws: LaunchModeError.rehearsalUnreadable) { try home.mode(loopA.path + "/x") }
        #expect(throws: LaunchModeError.rehearsalUnreadable) { try home.mode("loopA/../rehearsal") }
    }

    @Test("aceita uma cadeia de 32 atalhos, como o sistema, e recusa uma de 33")
    func refusesAChainOfMoreThan32Links() throws {
        let home = try FakeHome()
        let elsewhere = home.url.appending(path: "elsewhere", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: elsewhere, withIntermediateDirectories: true)
        // `chain0` → `chain1` → … → `chain32` → `elsewhere`: 33 atalhos a partir
        // de `chain0`, 32 a partir de `chain1`.
        var next = elsewhere
        for index in (0...32).reversed() { next = try home.link("chain\(index)", to: next) }

        let thirtyTwo = try home.mode("chain1/rehearsal")
        #expect(thirtyTwo.appFolder.url.path == elsewhere.path + "/rehearsal")
        #expect(throws: LaunchModeError.rehearsalUnreadable) { try home.mode("chain0/rehearsal") }
        #expect(throws: LaunchModeError.rehearsalUnreadable) { try home.mode("chain0") }
    }

    @Test("recusa um caminho que o disco não deixa ler, e não o trata como um nome por criar")
    func refusesAPathTheDiskCannotRead() throws {
        let home = try FakeHome()
        let locked = home.url.appending(path: "locked", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: locked, withIntermediateDirectories: true)
        try FileManager.default.setAttributes([.posixPermissions: 0o000], ofItemAtPath: locked.path)
        defer { try? FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: locked.path) }

        #expect(throws: LaunchModeError.rehearsalUnreadable) { try home.mode(locked.path + "/rehearsal") }
    }

    @Test("recusa um caminho que passa por um ficheiro, ou com um nome comprido demais para o disco")
    func refusesAPathThroughAFileOrWithANameTooLong() throws {
        let home = try FakeHome()
        let file = home.url.appending(path: "plain")
        try Data().write(to: file)

        #expect(throws: LaunchModeError.rehearsalUnreadable) { try home.mode(file.path + "/rehearsal") }
        #expect(throws: LaunchModeError.rehearsalUnreadable) {
            try home.mode(home.url.path + "/" + String(repeating: "x", count: 300) + "/rehearsal")
        }
    }

    @Test("a recusa diz porquê, como a de --rehearsal com --fixture")
    func theRefusalSaysWhy() {
        #expect(LaunchModeError.rehearsalInAppFolder.message == "--rehearsal cannot use the app's folder")
    }

    @Test("a recusa de um caminho que o disco não deixa ler diz porquê, como a do servidor falso")
    func theUnreadableRefusalSaysWhy() {
        #expect(
            LaunchModeError.rehearsalUnreadable.message
                == "--rehearsal cannot be read on disk: a loop of links, too many links or no permission")
    }
}
