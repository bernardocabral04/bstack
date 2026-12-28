import Foundation
import Testing

@testable import CPAQuotasKit

// A memória dos avisos em disco, numa pasta falsa: uma pasta temporária por
// teste, apagada no fim. Nenhum teste escreve na pasta real da app.

/// A hora em que as situações fictícias se esquecem.
private let forgetAt = Date(timeIntervalSince1970: 1_797_700_000)

/// Uma memória com os seis casos de marca, com e sem hora de esquecer.
private let everyMark = SituationMemory(entries: [
    SituationHash(hex: "a1"): .init(mark: .seenOnce),
    SituationHash(hex: "a2"): .init(mark: .notified),
    SituationHash(hex: "a3"): .init(mark: .notified, forgetAt: forgetAt),
    SituationHash(hex: "a4"): .init(mark: .named(by: .personal)),
    SituationHash(hex: "a5"): .init(mark: .named(by: .studio), forgetAt: forgetAt),
    SituationHash(hex: "a6"): .init(mark: .noticeKept),
    SituationHash(hex: "a7"): .init(mark: .notifiedThreshold(.attention, holdsNotice: true), forgetAt: forgetAt),
    SituationHash(hex: "a8"): .init(mark: .notifiedThreshold(.critical, holdsNotice: false), forgetAt: forgetAt),
    SituationHash(hex: "a9"): .init(mark: .withdrawn(namedBy: .work), forgetAt: forgetAt),
    SituationHash(hex: "b1"): .init(mark: .withdrawn(namedBy: nil), forgetAt: forgetAt),
])

@Suite("A memória dos avisos em disco")
struct SituationMemoryFileTests {
    @Test("Sem ficheiro não há memória, e ler não cria nada")
    func missing() throws {
        try withFakeAppFolder { folder in
            #expect(SituationMemoryFile(folder: folder).load() == nil)
            #expect(FileManager.default.fileExists(atPath: folder.path) == false)
        }
    }

    @Test("O que se grava volta como foi, com as seis marcas e as horas de esquecer")
    func roundTrip() throws {
        try withFakeAppFolder { folder in
            try SituationMemoryFile(folder: folder).save(everyMark)

            #expect(SituationMemoryFile(folder: folder).load() == everyMark)
        }
    }

    @Test("Uma memória vazia é memória: não é a falta dela")
    func empty() throws {
        try withFakeAppFolder { folder in
            try SituationMemoryFile(folder: folder).save(SituationMemory())

            #expect(SituationMemoryFile(folder: folder).load() == SituationMemory())
        }
    }

    @Test("Um ficheiro ilegível trata-se como falta de memória, e a gravação seguinte substitui-o")
    func unreadable() throws {
        try withFakeAppFolder { folder in
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            let file = folder.appendingPathComponent(SituationMemoryFile.fileName)
            try Data("{ not a memory".utf8).write(to: file)
            let memory = SituationMemoryFile(folder: folder)

            #expect(memory.load() == nil)

            try memory.save(everyMark)
            #expect(memory.load() == everyMark)
        }
    }

    @Test(
        "Um valor que esta versão não conhece deixa o ficheiro ilegível, nunca uma situação a menos",
        arguments: [
            ("\"notified\"", "\"announced\""),
            ("\"critical\"", "\"urgent\""),
            ("\"studio\"", "\"Not a pool\""),
        ])
    func unknownValue(known: String, unknown: String) throws {
        try withFakeAppFolder { folder in
            let memory = SituationMemoryFile(folder: folder)
            try memory.save(everyMark)
            let file = folder.appendingPathComponent(SituationMemoryFile.fileName)
            let text = try #require(String(data: try Data(contentsOf: file), encoding: .utf8))
            #expect(text.contains(known))
            try Data(text.replacingOccurrences(of: known, with: unknown).utf8).write(to: file)

            #expect(memory.load() == nil)
        }
    }

    @Test("O ficheiro e a pasta que ele cria só são do dono, e na pasta não sobra mais nada")
    func ownerOnly() throws {
        try withFakeAppFolder { folder in
            let memory = SituationMemoryFile(folder: folder)
            try memory.save(everyMark)
            try memory.save(SituationMemory())

            let file = folder.appendingPathComponent("notification-memory.json")
            #expect(try permissions(of: file) == 0o600)
            #expect(try permissions(of: folder) == 0o700)
            #expect(try FileManager.default.contentsOfDirectory(atPath: folder.path) == ["notification-memory.json"])
        }
    }

    @Test("Em disco fica, por situação, só o hash, o que já foi avisado e a hora em que se esquece")
    func onlyHashes() throws {
        try withFakeAppFolder { folder in
            try SituationMemoryFile(folder: folder).save(everyMark)

            let data = try Data(contentsOf: folder.appendingPathComponent(SituationMemoryFile.fileName))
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
            #expect(keys == ["entries", "hash", "mark", "threshold", "holdsNotice", "pool", "forgetAt"])
        }
    }

    @Test("A memória que as regras devolvem de uma consulta não leva endereços, modelos nem percentagens para o disco")
    func nothingRead() throws {
        try withFakeAppFolder { folder in
            var run = SituationRun()
            let pause = ModelPause(model: "opus-secret-model", until: queryNow.addingTimeInterval(hour), httpStatus: 429)
            let refresh = workConsulted(
                quotaAccount(17.25, at: queryNow, address: "w…@example.com"),
                account("r…@example.org", provider: .codex, state: .tokenExpired, pauses: [pause]))
            run.refresh(refresh)
            run.refresh(refresh)
            let memory = try #require(run.memory)
            #expect(memory.entries.count == 3)

            try SituationMemoryFile(folder: folder).save(memory)

            let data = try Data(contentsOf: folder.appendingPathComponent(SituationMemoryFile.fileName))
            let text = try #require(String(data: data, encoding: .utf8))
            for forbidden in ["example", "…", "claude", "codex", "opus", "secret", "17.25", "id-"] {
                #expect(text.localizedCaseInsensitiveContains(forbidden) == false, "a memória tem «\(forbidden)»")
            }
            #expect(SituationMemoryFile(folder: folder).load() == memory)
        }
    }
}

private func permissions(of url: URL) throws -> Int? {
    (try FileManager.default.attributesOfItem(atPath: url.path)[.posixPermissions] as? NSNumber)?.intValue
}
