import Foundation
import Testing

@testable import CPAQuotasKit

// O registo de alterações em disco, numa pasta falsa: uma pasta temporária por
// teste, apagada no fim. Nenhum teste escreve na pasta real da app.

/// Corre o teste com uma pasta falsa, que ainda não existe, e apaga-a no fim.
private func withFakeFolder(_ body: (URL) throws -> Void) throws {
    let folder = FileManager.default.temporaryDirectory
        .appendingPathComponent("cpa-quotas-change-log-tests-\(UUID().uuidString)", isDirectory: true)
        .appendingPathComponent("CPA Quotas", isDirectory: true)
    defer { try? FileManager.default.removeItem(at: folder.deletingLastPathComponent()) }
    try body(folder)
}

/// A hora dada aos testes: quarta-feira, 16 de dezembro de 2026, 17:58 UTC.
private let intentTime = Date(timeIntervalSince1970: 1_797_443_880)
private let outcomeTime = intentTime.addingTimeInterval(4)

/// Uma conta fictícia cujo `name` e cujo `id` trazem o endereço completo, com
/// uma medição e uma pausa: o que o registo nunca pode guardar.
private func logAccount(
    _ masked: String = "w…@example.com",
    full: String = "walter@example.com",
    pool: Pool = .work,
    provider: Provider = .claude,
    state: AccountState = .active,
    priority: Int = -1
) -> Account {
    Account(
        pool: pool,
        provider: provider,
        id: CredentialID("id-\(full)"),
        credentialName: CredentialName("\(provider.name.lowercased())-\(full).json"),
        identityHash: AccountHash(hex: String(repeating: "ab", count: 32)),
        maskedAddress: masked,
        state: state,
        priority: priority,
        modelPauses: [ModelPause(model: "opus-secret-model", until: intentTime.addingTimeInterval(600), httpStatus: 429)],
        windows: [
            QuotaWindow(
                name: "7d", kind: .general, duration: 604_800, reset: intentTime.addingTimeInterval(86_400),
                reading: Reading(remainingPercent: 41.25, observedAt: intentTime))
        ]
    )
}

/// A intenção de desativar a conta fictícia no Work.
private func disableIntent(id: UUID = UUID(), at time: Date = intentTime) -> ChangeLogEntry {
    ChangeLogEntry(
        id: id, time: time, pool: .work, provider: .claude, action: .disable,
        accounts: [ChangeLogAccount(logAccount(), after: ChangeLogFields(disabled: true))])
}

@Suite("O registo de alterações em disco")
struct ChangeLogFileTests {
    @Test("Sem ficheiro, o registo não tem ações")
    func empty() throws {
        try withFakeFolder { folder in
            let entries = try ChangeLogFile(folder: folder).entries()
            #expect(entries == [])
            #expect(FileManager.default.fileExists(atPath: folder.path) == false)
        }
    }

    @Test("A intenção fica em disco, sem desfecho, logo que se regista")
    func intent() throws {
        try withFakeFolder { folder in
            let intent = disableIntent()

            try ChangeLogFile(folder: folder).record(intent)

            let read = try ChangeLogFile(folder: folder).entries()
            #expect(read == [intent])
            #expect(read.first?.outcome == nil)
            #expect(read.first?.time == intentTime)
            #expect(read.first?.isInterruptedAction == true)
            #expect(FileManager.default.fileExists(atPath: folder.appendingPathComponent("change-log.json").path))
        }
    }

    @Test("O desfecho fecha a intenção, e só essa")
    func outcome() throws {
        try withFakeFolder { folder in
            let log = ChangeLogFile(folder: folder)
            let first = disableIntent()
            let second = disableIntent(at: intentTime.addingTimeInterval(60))
            try log.record(first)
            try log.record(second)

            try log.recordOutcome(ChangeLogOutcome(.done, at: outcomeTime), of: first.id)

            let read = try log.entries()
            #expect(read.map(\.id) == [first.id, second.id])
            #expect(read[0].outcome == ChangeLogOutcome(.done, at: outcomeTime))
            #expect(read[0].isInterruptedAction == false)
            #expect(read[0].accounts == first.accounts)
            #expect(read[1] == second)
        }
    }

    @Test("Um desfecho para uma ação que o registo não tem é um erro, e nada se escreve")
    func outcomeWithoutIntent() throws {
        try withFakeFolder { folder in
            let log = ChangeLogFile(folder: folder)
            let intent = disableIntent()
            try log.record(intent)

            #expect(throws: ChangeLogError.unknownEntry) {
                try log.recordOutcome(ChangeLogOutcome(.done, at: outcomeTime), of: UUID())
            }
            let kept = try log.entries()
            #expect(kept == [intent])
        }
    }

    @Test("Ficam as últimas 100 ações: a mais antiga sai quando entra a 101.ª")
    func lastHundred() throws {
        try withFakeFolder { folder in
            let log = ChangeLogFile(folder: folder)
            let intents = (0..<103).map { disableIntent(at: intentTime.addingTimeInterval(Double($0))) }

            for intent in intents { try log.record(intent) }

            let read = try log.entries()
            #expect(read.count == 100)
            #expect(read == Array(intents[3...]))
        }
    }

    @Test("O registo conhece os quatro tipos de ação", arguments: ChangeLogAction.allCases)
    func actions(action: ChangeLogAction) throws {
        try withFakeFolder { folder in
            let entry = ChangeLogEntry(
                id: UUID(), time: intentTime, pool: .studio, provider: .codex, action: action,
                accounts: [
                    ChangeLogAccount(
                        logAccount(pool: .studio, provider: .codex),
                        after: ChangeLogFields(disabled: false, priority: 3))
                ])

            try ChangeLogFile(folder: folder).record(entry)

            let read = try ChangeLogFile(folder: folder).entries()
            #expect(read == [entry])
        }
    }

    @Test("Os quatro tipos de ação são desativar, reativar, mudar prioridades e reautenticar")
    func fourActions() {
        #expect(ChangeLogAction.allCases.map(\.rawValue) == ["disable", "enable", "changePriorities", "reauthenticate"])
    }

    @Test("Cada pool e cada provider voltam do disco como foram")
    func poolsAndProviders() throws {
        try withFakeFolder { folder in
            let log = ChangeLogFile(folder: folder)
            var written: [ChangeLogEntry] = []
            for pool in Pool.allCases {
                for provider in Provider.allCases {
                    let entry = ChangeLogEntry(
                        id: UUID(), time: intentTime, pool: pool, provider: provider, action: .enable,
                        accounts: [ChangeLogAccount(logAccount(pool: pool, provider: provider, state: .disabled), after: ChangeLogFields(disabled: false))])
                    try log.record(entry)
                    written.append(entry)
                }
            }

            let read = try log.entries()
            #expect(read == written)
        }
    }

    @Test("Cada desfecho volta do disco como foi", arguments: ChangeLogOutcome.Result.allCases)
    func outcomes(result: ChangeLogOutcome.Result) throws {
        try withFakeFolder { folder in
            let log = ChangeLogFile(folder: folder)
            let intent = disableIntent()
            try log.record(intent)

            try log.recordOutcome(ChangeLogOutcome(result, at: outcomeTime), of: intent.id)

            let recorded = try log.entries().first?.outcome
            #expect(recorded == ChangeLogOutcome(result, at: outcomeTime))
        }
    }

    @Test("Uma mudança de prioridades guarda o número de cada conta antes e depois")
    func priorities() throws {
        try withFakeFolder { folder in
            let entry = ChangeLogEntry(
                id: UUID(), time: intentTime, pool: .personal, provider: .claude, action: .changePriorities,
                accounts: [
                    ChangeLogAccount(logAccount("m…@example.org", full: "maria@example.org", pool: .personal, priority: -2), after: ChangeLogFields(priority: -1)),
                    ChangeLogAccount(logAccount("a…@example.com", full: "ana@example.com", pool: .personal, priority: -1), after: ChangeLogFields(priority: -2)),
                ])

            try ChangeLogFile(folder: folder).record(entry)

            let read = try #require(try ChangeLogFile(folder: folder).entries().first)
            #expect(read.accounts.map(\.maskedAddress) == ["m…@example.org", "a…@example.com"])
            #expect(read.accounts.map(\.before) == [ChangeLogFields(priority: -2), ChangeLogFields(priority: -1)])
            #expect(read.accounts.map(\.after) == [ChangeLogFields(priority: -1), ChangeLogFields(priority: -2)])
        }
    }

    @Test("Uma reautenticação regista só o desfecho e nunca é uma ação interrompida")
    func reauthentication() throws {
        try withFakeFolder { folder in
            let account = logAccount("r…@example.org", full: "rui@example.org", provider: .codex, state: .tokenExpired)
            let entry = ChangeLogEntry(
                id: UUID(), time: outcomeTime, pool: .work, provider: .codex, action: .reauthenticate,
                accounts: [ChangeLogAccount(account, after: ChangeLogFields())],
                outcome: ChangeLogOutcome(.identityRefused, at: outcomeTime))

            try ChangeLogFile(folder: folder).record(entry)

            let read = try #require(try ChangeLogFile(folder: folder).entries().first)
            #expect(read == entry)
            #expect(read.accounts.first?.before == ChangeLogFields())
            #expect(read.isInterruptedAction == false)
            var withoutOutcome = entry
            withoutOutcome.outcome = nil
            #expect(withoutOutcome.isInterruptedAction == false)
        }
    }
}

@Suite("O que o registo de alterações guarda de uma conta")
struct ChangeLogAccountTests {
    @Test("O antes sai da conta, só nos campos que a ação muda")
    func before() {
        let disabling = ChangeLogAccount(logAccount(priority: 7), after: ChangeLogFields(disabled: true))
        let enabling = ChangeLogAccount(logAccount(state: .disabled), after: ChangeLogFields(disabled: false))
        let moving = ChangeLogAccount(logAccount(priority: 7), after: ChangeLogFields(priority: 6))

        #expect(disabling.before == ChangeLogFields(disabled: false))
        #expect(enabling.before == ChangeLogFields(disabled: true))
        #expect(moving.before == ChangeLogFields(priority: 7))
    }

    @Test("Da conta ficam só o endereço mascarado e o hash que a identifica")
    func identity() {
        let account = ChangeLogAccount(logAccount(), after: ChangeLogFields(disabled: true))

        #expect(account.maskedAddress == "w…@example.com")
        #expect(account.identityHash == AccountHash(hex: String(repeating: "ab", count: 32)))
    }
}

@Suite("O registo de alterações: só o utilizador o lê, e sem dados que não deve ter")
struct ChangeLogPrivacyTests {
    private func permissions(of url: URL) throws -> Int? {
        (try FileManager.default.attributesOfItem(atPath: url.path)[.posixPermissions] as? NSNumber)?.intValue
    }

    @Test("O ficheiro só é legível pelo dono, da primeira escrita em diante")
    func ownerOnly() throws {
        try withFakeFolder { folder in
            let log = ChangeLogFile(folder: folder)
            let file = folder.appendingPathComponent(ChangeLogFile.fileName)
            let intent = disableIntent()

            try log.record(intent)
            let fileMode = try permissions(of: file)
            #expect(fileMode == 0o600)
            let folderMode = try permissions(of: folder)
            #expect(folderMode == 0o700)

            try log.recordOutcome(ChangeLogOutcome(.restored, at: outcomeTime), of: intent.id)
            let fileModeAfter = try permissions(of: file)
            #expect(fileModeAfter == 0o600)
        }
    }

    @Test("Um ficheiro que já lá estava aberto a outros fica só do dono na escrita seguinte")
    func tightensExistingFile() throws {
        try withFakeFolder { folder in
            let log = ChangeLogFile(folder: folder)
            let file = folder.appendingPathComponent(ChangeLogFile.fileName)
            try log.record(disableIntent())
            try FileManager.default.setAttributes([.posixPermissions: 0o644], ofItemAtPath: file.path)

            try log.record(disableIntent())

            let fileMode = try permissions(of: file)
            #expect(fileMode == 0o600)
        }
    }

    @Test("Uma pasta da app que já existe fica como estava")
    func existingFolder() throws {
        try withFakeFolder { folder in
            try FileManager.default.createDirectory(
                at: folder, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o755])

            try ChangeLogFile(folder: folder).record(disableIntent())

            let folderMode = try permissions(of: folder)
            #expect(folderMode == 0o755)
        }
    }

    @Test("Na pasta fica um só ficheiro: nada sobra de uma escrita")
    func oneFile() throws {
        try withFakeFolder { folder in
            let log = ChangeLogFile(folder: folder)
            let intent = disableIntent()
            try log.record(intent)
            try log.recordOutcome(ChangeLogOutcome(.done, at: outcomeTime), of: intent.id)

            let files = try FileManager.default.contentsOfDirectory(atPath: folder.path)
            #expect(files == ["change-log.json"])
        }
    }

    @Test("O que se escreve não tem chaves, tokens, endereços completos nem medições")
    func nothingPrivate() throws {
        try withFakeFolder { folder in
            let log = ChangeLogFile(folder: folder)
            // Com identificadores fixos, para um algarismo ao acaso não passar por uma medição.
            let movingID = try #require(UUID(uuidString: "00000000-0000-0000-0000-00000000000A"))
            let disablingID = try #require(UUID(uuidString: "00000000-0000-0000-0000-00000000000B"))
            let moving = ChangeLogEntry(
                id: movingID, time: intentTime, pool: .work, provider: .claude, action: .changePriorities,
                accounts: [
                    ChangeLogAccount(logAccount(priority: -1), after: ChangeLogFields(priority: -2)),
                    ChangeLogAccount(logAccount("d…@example.org", full: "dora@example.org", priority: -2), after: ChangeLogFields(priority: -1)),
                ])
            let disabling = disableIntent(id: disablingID)
            try log.record(moving)
            try log.record(disabling)
            try log.recordOutcome(ChangeLogOutcome(.notRestored, at: outcomeTime), of: moving.id)

            let data = try Data(contentsOf: folder.appendingPathComponent(ChangeLogFile.fileName))
            let text = try #require(String(data: data, encoding: .utf8))

            for forbidden in ["walter", "dora@", "claude-", ".json", "id-", "opus", "41.25", "429", "7d", "token", "key", "secret"] {
                #expect(text.localizedCaseInsensitiveContains(forbidden) == false, "o registo tem «\(forbidden)»")
            }
            #expect(text.contains("w…@example.com"))

            // Os nomes dos campos são só os do registo: nenhum outro campo de uma conta chega ao disco.
            var keys: Set<String> = []
            func collect(_ value: Any) {
                if let object = value as? [String: Any] {
                    for (key, value) in object {
                        keys.insert(key)
                        collect(value)
                    }
                } else if let array = value as? [Any] {
                    array.forEach(collect)
                }
            }
            collect(try JSONSerialization.jsonObject(with: data))
            #expect(
                keys == [
                    "entries", "id", "time", "pool", "provider", "action", "accounts", "maskedAddress",
                    "identityHash", "before", "after", "priority", "disabled", "outcome", "result",
                ])
        }
    }

    @Test("Um registo que não se consegue ler é um erro, e a escrita seguinte não o apaga")
    func unreadable() throws {
        try withFakeFolder { folder in
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            let file = folder.appendingPathComponent(ChangeLogFile.fileName)
            let garbage = Data("{ not a change log".utf8)
            try garbage.write(to: file)
            let log = ChangeLogFile(folder: folder)

            #expect(throws: ChangeLogError.unreadable) { try log.entries() }
            #expect(throws: ChangeLogError.unreadable) { try log.record(disableIntent()) }
            #expect(throws: ChangeLogError.unreadable) {
                try log.recordOutcome(ChangeLogOutcome(.done, at: outcomeTime), of: UUID())
            }
            let left = try Data(contentsOf: file)
            #expect(left == garbage)
        }
    }

    @Test("Um registo com um valor que esta versão não conhece não se lê como se estivesse vazio")
    func unknownValue() throws {
        try withFakeFolder { folder in
            let log = ChangeLogFile(folder: folder)
            try log.record(disableIntent())
            let file = folder.appendingPathComponent(ChangeLogFile.fileName)
            let text = try #require(String(data: try Data(contentsOf: file), encoding: .utf8))
            try Data(text.replacingOccurrences(of: "\"disable\"", with: "\"rename\"").utf8).write(to: file)

            #expect(throws: ChangeLogError.unreadable) { try log.entries() }
        }
    }

    @Test("Um desfecho que esta versão não conhece também não se lê")
    func unknownOutcome() throws {
        try withFakeFolder { folder in
            let log = ChangeLogFile(folder: folder)
            let intent = disableIntent()
            try log.record(intent)
            try log.recordOutcome(ChangeLogOutcome(.done, at: outcomeTime), of: intent.id)
            let file = folder.appendingPathComponent(ChangeLogFile.fileName)
            let text = try #require(String(data: try Data(contentsOf: file), encoding: .utf8))
            try Data(text.replacingOccurrences(of: "\"done\"", with: "\"vanished\"").utf8).write(to: file)

            #expect(throws: ChangeLogError.unreadable) { try log.entries() }
        }
    }
}
