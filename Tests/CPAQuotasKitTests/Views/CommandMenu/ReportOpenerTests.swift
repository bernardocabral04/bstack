import Foundation
import Testing

@testable import CPAQuotasKit

@Suite("«Open Report»: quando o comando de relatório está instalado")
struct ReportOpenerTests {
    /// Uma pasta pessoal fictícia, numa pasta temporária, com `~/.local/bin`.
    private func withHome(_ body: (_ home: URL, _ bin: URL) throws -> Void) throws {
        let home = FileManager.default.temporaryDirectory
            .appending(path: "cpa-quotas-report-\(UUID().uuidString)", directoryHint: .isDirectory)
        let bin = home.appending(path: ".local/bin", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: bin, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: home) }
        try body(home, bin)
    }

    private func canOpen(_ home: URL) -> Bool {
        ReportOpener(home: home, resources: nil).canOpen
    }

    private func write(_ file: URL, permissions: Int) throws {
        try Data("#!/bin/sh\n".utf8).write(to: file)
        try FileManager.default.setAttributes([.posixPermissions: permissions], ofItemAtPath: file.path)
    }

    @Test("aparece quando o comando existe em ~/.local/bin e é executável")
    func showsWhenTheCommandIsExecutable() throws {
        try withHome { home, bin in
            try write(bin.appending(path: "cpa-status"), permissions: 0o755)
            #expect(canOpen(home))
        }
    }

    @Test("não aparece sem o comando: a app funciona sem ele")
    func hidesWithoutTheCommand() throws {
        try withHome { home, bin in
            #expect(!canOpen(home))
            // Outro comando do CLI de gestão não conta.
            try write(bin.appending(path: "cpa-accounts"), permissions: 0o755)
            #expect(!canOpen(home))
        }
    }

    @Test("não aparece quando o comando não é executável")
    func hidesWhenTheCommandIsNotExecutable() throws {
        try withHome { home, bin in
            try write(bin.appending(path: "cpa-status"), permissions: 0o644)
            #expect(!canOpen(home))
        }
    }

    @Test("não aparece quando o que lá está é uma pasta")
    func hidesWhenItIsAFolder() throws {
        try withHome { home, bin in
            try FileManager.default.createDirectory(
                at: bin.appending(path: "cpa-status"), withIntermediateDirectories: false)
            #expect(!canOpen(home))
        }
    }

    @Test("aparece quando o comando é um atalho para um executável, como o instalador do CLI o deixa")
    func showsWhenTheCommandIsALinkToAnExecutable() throws {
        try withHome { home, bin in
            let target = home.appending(path: "cpa_status.py")
            try write(target, permissions: 0o755)
            try FileManager.default.createSymbolicLink(at: bin.appending(path: "cpa-status"), withDestinationURL: target)
            #expect(canOpen(home))
        }
    }

    @Test("não aparece quando o atalho aponta para um ficheiro que já não existe")
    func hidesWhenTheLinkIsBroken() throws {
        try withHome { home, bin in
            try FileManager.default.createSymbolicLink(
                at: bin.appending(path: "cpa-status"), withDestinationURL: home.appending(path: "gone.py"))
            #expect(!canOpen(home))
        }
    }
}
