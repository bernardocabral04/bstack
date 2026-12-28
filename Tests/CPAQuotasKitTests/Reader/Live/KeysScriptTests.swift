import Foundation
import Testing

@testable import CPAQuotasKit

// O script das chaves, numa pasta pessoal temporária e com um `security` falso à
// frente no caminho: o Keychain verdadeiro nunca é lido nem escrito. O que o
// script guarda lê-se com os adaptadores da app, que são quem o vai ler.

@Suite("O script das chaves")
struct KeysScriptTests {
    @Test("Guarda as três chaves num só item e escreve o endereço e a porta de cada pool")
    func storesTheKeysAndWritesTheSettings() throws {
        let mac = try FakeMac()

        let run = try mac.runKeysScript(answers: [
            "192.0.2.10", "8317", "fake-key-personal",
            "pool-work.test", "8318", "fake=key/work+1",
            "fd00::12", "8319", "fake-key-studio",
        ])

        #expect(run.status == 0)
        // Um só item, com o serviço da app.
        #expect(
            mac.keychainCommands == [
                "add-generic-password -U -s org.cpa-management.quotas -a management-keys -X <hex>"
            ])
        #expect(
            mac.storedKeys == [
                .personal: ManagementKey("fake-key-personal"),
                .work: ManagementKey("fake=key/work+1"),
                .studio: ManagementKey("fake-key-studio"),
            ])
        #expect(
            mac.settings == [
                .personal: PoolEndpoint(address: "192.0.2.10", port: 8317),
                .work: PoolEndpoint(address: "pool-work.test", port: 8318),
                .studio: PoolEndpoint(address: "fd00::12", port: 8319),
            ])
    }

    @Test("Uma chave nunca é impressa nem passa pelos argumentos do security")
    func aKeyIsNeverPrintedNorPassedAsAnArgument() throws {
        let mac = try FakeMac()

        let run = try mac.runKeysScript(answers: [
            "192.0.2.10", "8317", "fake-key-personal",
            "192.0.2.11", "8318", "fake-key-work",
            "192.0.2.12", "8319", "fake-key-studio",
        ])
        // Correr outra vez lê o item guardado: também aí nada se imprime.
        let again = try mac.runKeysScript(answers: ["", "", "", "", "", "", "", "", ""])

        for text in [run.output, again.output, mac.securityArguments] {
            #expect(!text.contains("fake-key"))
        }
        #expect(mac.securityArguments.contains("find-generic-password"))
        // Nem fica em nenhum ficheiro da pasta pessoal.
        #expect(try mac.homeFilesContaining("fake-key").isEmpty)
        #expect(try mac.homeFilesContaining("192.0.2.11") == ["settings.json"])
    }

    @Test("Uma chave com sinais que a shell expandiria guarda-se e mantém-se tal como foi escrita")
    func aKeyWithShellPatternCharactersIsKeptAsWritten() throws {
        let mac = try FakeMac()
        let key = #"fake*key?[a-z]$HOME`id`\x'"%s"#

        _ = try mac.runKeysScript(answers: ["192.0.2.10", "8317", key, "", "", "", ""])
        let again = try mac.runKeysScript(answers: ["", "", "", "", "fake-key-work", "", ""])

        #expect(again.status == 0)
        #expect(mac.storedKeys == [.personal: ManagementKey(key), .work: ManagementKey("fake-key-work")])
    }

    @Test("As definições e a sua pasta são só de quem usa o Mac")
    func theSettingsBelongToTheUserOnly() throws {
        let mac = try FakeMac()

        _ = try mac.runKeysScript(answers: ["192.0.2.10", "8317", "", "", "", "", ""])

        let manager = FileManager.default
        let folder = try manager.attributesOfItem(atPath: mac.appFolder.url.path)[.posixPermissions] as? Int
        let file = try manager.attributesOfItem(atPath: mac.appFolder.settingsFile.path)[.posixPermissions] as? Int
        #expect(folder == 0o700)
        #expect(file == 0o600)
        // Na pasta da app o script só cria as definições.
        #expect(try manager.contentsOfDirectory(atPath: mac.appFolder.url.path) == ["settings.json"])
    }

    @Test("Uma resposta vazia mantém o que estava guardado, e o item não é tocado")
    func anEmptyAnswerKeepsWhatWasStored() throws {
        let mac = try FakeMac()
        _ = try mac.runKeysScript(answers: [
            "192.0.2.10", "8317", "fake-key-personal",
            "192.0.2.11", "8318", "fake-key-work",
            "192.0.2.12", "8319", "fake-key-studio",
        ])

        let run = try mac.runKeysScript(answers: ["", "", "", "", "", "", "", "", ""])

        #expect(run.status == 0)
        #expect(mac.keychainCommands.count == 1)
        #expect(mac.storedKeys.count == 3)
        #expect(mac.settings[.work] == PoolEndpoint(address: "192.0.2.11", port: 8318))
        #expect(mac.settings.count == 3)
    }

    @Test("Mudar a chave de um pool mantém as dos outros e o resto das definições")
    func changingOneKeyKeepsTheOthers() throws {
        let mac = try FakeMac()
        _ = try mac.runKeysScript(answers: [
            "192.0.2.10", "8317", "fake-key-personal",
            "192.0.2.11", "8318", "fake-key-work",
            "192.0.2.12", "8319", "fake-key-studio",
        ])

        let run = try mac.runKeysScript(answers: ["", "", "", "", "9000", "fake-key-work-new", "", "", ""])

        #expect(run.status == 0)
        #expect(
            mac.storedKeys == [
                .personal: ManagementKey("fake-key-personal"),
                .work: ManagementKey("fake-key-work-new"),
                .studio: ManagementKey("fake-key-studio"),
            ])
        #expect(mac.settings[.work] == PoolEndpoint(address: "192.0.2.11", port: 9000))
        #expect(mac.settings[.personal] == PoolEndpoint(address: "192.0.2.10", port: 8317))
    }

    @Test("Um pool pode ficar sem endereço e sem chave: guarda-se o que há")
    func aPoolCanStayWithoutAddressAndKey() throws {
        let mac = try FakeMac()

        // Sem endereço não se pergunta pela porta.
        let run = try mac.runKeysScript(answers: ["", "", "192.0.2.11", "8318", "fake-key-work", "", ""])

        #expect(run.status == 0)
        #expect(mac.storedKeys == [.work: ManagementKey("fake-key-work")])
        #expect(mac.settings == [.work: PoolEndpoint(address: "192.0.2.11", port: 8318)])
    }

    @Test("Sem nenhuma chave dada não se cria o item")
    func withoutAnyKeyNoItemIsCreated() throws {
        let mac = try FakeMac()

        let run = try mac.runKeysScript(answers: ["192.0.2.10", "8317", "", "", "", "", ""])

        #expect(run.status == 0)
        #expect(mac.keychainCommands.isEmpty)
        #expect(mac.settings == [.personal: PoolEndpoint(address: "192.0.2.10", port: 8317)])
    }

    @Test(
        "Uma resposta que não serve recusa-se, e nada se guarda",
        arguments: [
            ["http://192.0.2.10", "8317", "fake-key-personal"],
            ["192.0.2.10/admin", "8317", "fake-key-personal"],
            ["192.0.2.10:8317", "8317", "fake-key-personal"],
            ["192.0.2.10", "0", "fake-key-personal"],
            ["192.0.2.10", "65536", "fake-key-personal"],
            ["192.0.2.10", "08317", "fake-key-personal"],
            ["192.0.2.10", "port", "fake-key-personal"],
            ["192.0.2.10", "8317", "fake key personal"],
            ["192.0.2.10", "8317", "fake-key-pérsonal"],
        ])
    func anAnswerThatDoesNotFitIsRefused(first: [String]) throws {
        let mac = try FakeMac()

        let run = try mac.runKeysScript(answers: first + ["", "", "", ""])

        #expect(run.status == 1)
        #expect(mac.keychainCommands.isEmpty)
        #expect(mac.settings.isEmpty)
        #expect(!run.output.contains("fake"))
    }

    @Test("The app reads the pools, their order, the scheme and the keys that the script stores for other names")
    func otherPoolNames() throws {
        let mac = try FakeMac()
        let (zeta, clientA) = (try #require(Pool(id: "zeta")), try #require(Pool(id: "client-a")))

        let run = try mac.runKeysScript(
            answers: [
                "zeta.test", "https", "8443", "fake-key-zeta",
                "192.0.2.11", "http", "8318", "fake-key-client-a",
            ],
            command: ["setup", "zeta", "client-a"])

        #expect(run.status == 0)
        let pools = try SettingsFile(folder: mac.appFolder).pools()
        #expect(pools == [zeta, clientA])
        #expect(
            mac.settings == [
                zeta: PoolEndpoint(address: "zeta.test", port: 8443, scheme: .https),
                clientA: PoolEndpoint(address: "192.0.2.11", port: 8318, scheme: .http),
            ])
        #expect(
            Pool.$scopedCatalog.withValue(pools) { mac.storedKeys }
                == [zeta: ManagementKey("fake-key-zeta"), clientA: ManagementKey("fake-key-client-a")])
    }

    @Test("Se o Keychain não guardar as chaves, o script falha")
    func failsWhenTheKeychainDoesNotStore() throws {
        let mac = try FakeMac(keychainStores: false)

        let run = try mac.runKeysScript(answers: ["192.0.2.10", "8317", "fake-key-personal", "", "", "", ""])

        #expect(run.status == 1)
        #expect(run.output.contains("the Keychain did not store the management keys"))
    }
}

/// Um Mac falso para o script das chaves: uma pasta pessoal temporária e um
/// `security` falso, que guarda o item num ficheiro dessa pasta e regista os
/// argumentos com que foi chamado. As chaves são fictícias.
private final class FakeMac {
    private static let script = URL(filePath: #filePath)
        .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        .deletingLastPathComponent().deletingLastPathComponent()
        .appending(path: "scripts/keys.sh")

    private let root: URL
    private var home: URL { root.appending(path: "home", directoryHint: .isDirectory) }
    private var bin: URL { root.appending(path: "bin", directoryHint: .isDirectory) }
    private var item: URL { root.appending(path: "keychain-item") }
    private var arguments: URL { root.appending(path: "security-arguments") }
    private var commands: URL { root.appending(path: "security-commands") }

    var appFolder: AppFolder { AppFolder.inLibrary(of: home) }

    /// - Parameter keychainStores: `false` para um Keychain que não guarda nada.
    init(keychainStores: Bool = true) throws {
        root = FileManager.default.temporaryDirectory
            .appending(path: "cpa-quotas-keys-\(UUID().uuidString)", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: bin, withIntermediateDirectories: true)
        let store = keychainStores ? #"printf '%s' "$hex" | xxd -r -p >"$FAKE_ITEM""# : ":"
        let security = """
            #!/bin/sh
            # Um `security` falso: o item é um ficheiro.
            printf '%s\\n' "$*" >>"$FAKE_ARGUMENTS"
            case "$1" in
            find-generic-password)
                [ -f "$FAKE_ITEM" ] || exit 44
                cat "$FAKE_ITEM"
                echo
                ;;
            -i)
                while IFS= read -r command; do
                    hex=${command##* -X }
                    printf '%s\\n' "${command% -X *} -X <hex>" >>"$FAKE_COMMANDS"
                    \(store)
                done
                ;;
            *) exit 2 ;;
            esac
            """
        let file = bin.appending(path: "security")
        try Data(security.utf8).write(to: file)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: file.path)
    }

    deinit {
        try? FileManager.default.removeItem(at: root)
    }

    /// Corre o script com as respostas dadas, uma por linha. A entrada não é um
    /// terminal: é o que há num teste.
    func runKeysScript(answers: [String], command: [String] = ["--legacy"]) throws -> (status: Int32, output: String) {
        let process = Process()
        process.executableURL = URL(filePath: "/bin/sh")
        process.arguments = [Self.script.path] + command
        process.environment = [
            "HOME": home.path,
            "PATH": "\(bin.path):/usr/bin:/bin",
            "FAKE_ITEM": item.path,
            "FAKE_ARGUMENTS": arguments.path,
            "FAKE_COMMANDS": commands.path,
        ]
        let input = Pipe()
        let output = Pipe()
        process.standardInput = input
        process.standardOutput = output
        process.standardError = output
        try process.run()
        input.fileHandleForWriting.write(Data(answers.map { $0 + "\n" }.joined().utf8))
        try input.fileHandleForWriting.close()
        let text = String(decoding: output.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self)
        process.waitUntilExit()
        return (process.terminationStatus, text)
    }

    /// As chaves que o item guardado tem, lidas como a app as lê.
    var storedKeys: [Pool: ManagementKey] {
        (try? Data(contentsOf: item)).map(ManagementKeysItem.keys) ?? [:]
    }

    /// As definições escritas, lidas como a app as lê.
    var settings: [Pool: PoolEndpoint] {
        SettingsFile(folder: appFolder).endpoints()
    }

    /// Os ficheiros da pasta pessoal que têm o texto dado, pelo nome.
    func homeFilesContaining(_ text: String) throws -> [String] {
        let files = FileManager.default.enumerator(at: home, includingPropertiesForKeys: [.isRegularFileKey])
        var found: [String] = []
        while let file = files?.nextObject() as? URL {
            guard try file.resourceValues(forKeys: [.isRegularFileKey]).isRegularFile == true else { continue }
            if String(decoding: try Data(contentsOf: file), as: UTF8.self).contains(text) {
                found.append(file.lastPathComponent)
            }
        }
        return found
    }

    /// Os comandos que chegaram ao `security` pela entrada, sem o conteúdo do item.
    var keychainCommands: [String] {
        lines(of: commands)
    }

    /// Todos os argumentos com que o `security` foi chamado.
    var securityArguments: String {
        lines(of: arguments).joined(separator: "\n")
    }

    private func lines(of file: URL) -> [String] {
        guard let text = try? String(contentsOf: file, encoding: .utf8) else { return [] }
        return text.split(separator: "\n").map(String.init)
    }
}
