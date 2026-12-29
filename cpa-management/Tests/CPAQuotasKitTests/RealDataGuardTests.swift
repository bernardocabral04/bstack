import Foundation
import Testing

// A guarda contra dados reais: nenhum ficheiro versionado tem um endereço fora
// dos domínios fictícios, incluindo a forma mascarada («m…@example.org»).

/// Os únicos domínios permitidos. Só nomes fictícios: esta lista não se alarga.
private let allowedDomains = ["example.com", "example.org"]
private let allowedTopLevelDomain = ".test"

/// Um endereço encontrado num texto, com o seu domínio.
private struct FoundAddress: Equatable {
    let text: String
    let domain: String

    /// O nome de uma imagem com a sua escala («icon_16x16@2x.png») tem a forma de
    /// um endereço e não é um. É uma regra de forma: não é um domínio permitido.
    var isImageScaleSuffix: Bool {
        domain.wholeMatch(of: #/[1-9]x\.(?:png|jpg|jpeg|gif|tiff|heic|icns|pdf)/#.ignoresCase()) != nil
    }

    var isFictitious: Bool {
        let domain = domain.lowercased()
        return allowedDomains.contains(domain) || domain.hasSuffix(allowedTopLevelDomain)
    }
}

/// Encontra tudo o que tem a forma de um endereço: uma parte local, a arroba
/// (ou `%40`, a sua forma num URL) e um domínio com pelo menos um ponto. A parte
/// local é qualquer coisa colada à arroba, para apanhar a forma mascarada seja
/// qual for o sinal da máscara («m…», «m***», «m·»).
private func addresses(in text: String) -> [FoundAddress] {
    let pattern = #/[^\s@]+(?:@|%40)((?:[\p{L}\p{N}](?:[\p{L}\p{N}\-]*[\p{L}\p{N}])?\.)+\p{L}[\p{L}\p{N}\-]*)/#
    return text.matches(of: pattern)
        .map { FoundAddress(text: String($0.0), domain: String($0.1)) }
        .filter { !$0.isImageScaleSuffix }
}

private func realAddresses(in text: String) -> [String] {
    addresses(in: text).filter { !$0.isFictitious }.map(\.text)
}

/// O comprimento mínimo, em caracteres, de um troço de texto dentro de um
/// binário. Em bytes ao acaso (uma imagem comprimida), troços mais curtos com a
/// forma de um endereço aparecem por acidente.
private let minimumTextRunInBinary = 10

/// Os troços de texto dentro de um binário: sequências de caracteres UTF-8 bem
/// formados e visíveis. Um byte de controlo, ou um que não seja UTF-8, acaba o troço.
private func textRuns(inBinary data: Data) -> [String] {
    var runs: [String] = []
    var run = String.UnicodeScalarView()
    func close() {
        if run.count >= minimumTextRunInBinary { runs.append(String(run)) }
        run.removeAll()
    }
    var bytes = data.makeIterator()
    var decoder = UTF8()
    decoding: while true {
        switch decoder.decode(&bytes) {
        case .scalarValue(let scalar):
            let isControl = scalar.value < 0x20 || (0x7F...0x9F).contains(scalar.value)
            if isControl { close() } else { run.append(scalar) }
        case .error:
            close()
        case .emptyInput:
            close()
            break decoding
        }
    }
    return runs
}

/// Os endereços fora da lista no conteúdo de um ficheiro. Um ficheiro de texto
/// lê-se inteiro. Num binário (com um byte nulo) leem-se os troços de texto UTF-8
/// que traz dentro, como os metadados de uma imagem, e só conta um domínio cuja
/// última parte comece por duas ou mais letras sem acento, como as de um domínio
/// verdadeiro: é o que afasta o ruído dos bytes ao acaso. O que vier colado a
/// seguir (o byte que fecha um campo de metadados) não esconde o endereço. Três limites: não se vê o que vier
/// comprimido, o que vier noutra codificação (UTF-16), nem um endereço isolado
/// num troço com menos de dez caracteres.
private func realAddresses(inFile data: Data) -> [String] {
    guard data.contains(0) else {
        return realAddresses(in: String(decoding: data, as: UTF8.self))
    }
    return textRuns(inBinary: data).flatMap { run in
        addresses(in: run)
            .filter { !$0.isFictitious && $0.domain.contains(#/\.[A-Za-z]{2,}[\p{L}\p{N}\-]*$/#) }
            .map(\.text)
    }
}

/// A raiz do repositório, a partir deste ficheiro: `Tests/CPAQuotasKitTests/`.
private let repositoryRoot = URL(filePath: #filePath)
    .deletingLastPathComponent()
    .deletingLastPathComponent()
    .deletingLastPathComponent()

/// Os ficheiros versionados e os que ainda não foram adicionados mas não estão
/// excluídos: um endereço real é apanhado antes do commit.
private func versionedFiles() throws -> [String] {
    let git = Process()
    git.executableURL = URL(filePath: "/usr/bin/env")
    git.arguments = ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"]
    git.currentDirectoryURL = repositoryRoot
    let output = Pipe()
    git.standardOutput = output
    try git.run()
    let data = output.fileHandleForReading.readDataToEndOfFile()
    git.waitUntilExit()
    guard git.terminationStatus == 0 else {
        throw GuardError.gitFailed(status: git.terminationStatus)
    }
    return String(decoding: data, as: UTF8.self).split(separator: "\0").map(String.init)
}

private enum GuardError: Error {
    case gitFailed(status: Int32)
}

@Suite("Guarda contra dados reais")
struct RealDataGuardTests {
    // Os endereços dos casos são montados em execução, para este ficheiro
    // não ter ele próprio um endereço fora da lista.
    private func address(_ local: String, _ domain: String) -> String { local + "@" + domain }

    @Test("os domínios fictícios passam, sem olhar a maiúsculas")
    func fictitiousDomainsPass() {
        let text = [
            address("maria", "example.com"),
            address("rui.silva+cpa", "example.org"),
            address("ana", "Example.COM"),
            address("k…", "example.org"),
            address("w", "pool.test"),
        ].joined(separator: " · ")
        #expect(addresses(in: text).count == 5)
        #expect(realAddresses(in: text) == [])
    }

    @Test("um endereço fora da lista falha, incluindo a forma mascarada")
    func realDomainsFail() {
        let real = [
            address("someone", "gmail" + ".com"),
            address("m…", "studio" + ".pt"),
            address("m***", "outlook" + ".com"),
            address("a", "example.net"),
            address("b", "notexample.com"),
            address("k", "mail.example" + ".org"),
            address("c", "example.com.evil" + ".io"),
            address("m·", "outlook" + ".com"),
            address("m●●", "outlook" + ".com"),
            address("m~", "outlook" + ".com"),
            address("j", "açores" + ".pt"),
            "someone%40" + "gmail" + ".com",
            address("a", "2x" + ".com"),
        ]
        for one in real {
            #expect(realAddresses(in: "Claude · \(one) in Work.") == [one])
        }
    }

    @Test("o que não é um endereço não conta")
    func nonAddressesAreIgnored() {
        let text = """
        @MainActor @testable import CPAQuotasKit
        exec "$@"
        icon @ 2x · user@localhost · 62% @ 18:40
        App.iconset/icon_16x16@2x.png · icon_512x512@2x.PNG · logo@3x.pdf
        func run(@escaping work: @Sendable () -> Void)
        """
        #expect(addresses(in: text) == [])
    }

    @Test("um binário lê-se pelos troços de texto que traz dentro, como os metadados de uma imagem")
    func binaryFilesAreReadByTheirTextRuns() {
        let noise = Data([0x89, 0x50, 0x4E, 0x47, 0x00, 0x00, 0x00, 0x0D, 0xFF, 0x00, 0x1A])
        func image(holding text: String) -> Data { noise + Data(text.utf8) + noise }

        let real = address("someone", "gmail" + ".com")
        #expect(realAddresses(inFile: image(holding: "Author: \(real)")) == [real])
        #expect(realAddresses(inFile: image(holding: "Author: " + address("maria", "example.com"))) == [])
        #expect(realAddresses(inFile: image(holding: "tEXtSoftware CPA Quotas brand sheet")) == [])
        // A forma mascarada da app e os domínios com acento são UTF-8 de vários bytes.
        for masked in [
            address("m…", "outlook" + ".com"), address("m●●", "studio" + ".pt"),
            address("j", "açores" + ".pt"), address("rui", "sapo" + ".pt"),
        ] {
            #expect(realAddresses(inFile: image(holding: masked)) == [masked])
        }
        #expect(realAddresses(inFile: image(holding: "Claude · " + address("m…", "example.org") + " in Work")) == [])
        // O byte que vem colado ao fim do endereço não o esconde.
        for glued in ["7", "-x", "Z9"] {
            let found = realAddresses(inFile: image(holding: "Author: " + real + glued))
            #expect(found == [real + glued])
        }
        // Um ficheiro de texto com um byte nulo perdido lê-se como os outros binários.
        let strayNull = Data("Claude · ".utf8) + Data([0x00]) + Data((address("m…", "outlook" + ".com") + " in Work\n").utf8)
        #expect(realAddresses(inFile: strayNull) == [address("m…", "outlook" + ".com")])
        // Um troço curto com a forma de um endereço é ruído de bytes ao acaso.
        #expect(realAddresses(inFile: noise + Data(address("q", "x.zz").utf8) + noise) == [])
    }

    @Test("nenhum ficheiro versionado tem um endereço fora dos domínios fictícios")
    func versionedFilesHoldOnlyFictitiousAddresses() throws {
        let files = try versionedFiles()
        // O repositório tem sempre ficheiros: uma lista vazia é a guarda sem ver nada.
        #expect(files.contains("Package.swift"))

        var found: [String] = []
        for file in files {
            let url = repositoryRoot.appending(path: file)
            // Um ficheiro apagado e ainda no índice não tem nada para ler, e um
            // submódulo é uma pasta. O que existe e não se consegue ler falha o teste.
            var isFolder: ObjCBool = false
            guard FileManager.default.fileExists(atPath: url.path, isDirectory: &isFolder),
                !isFolder.boolValue
            else { continue }
            let data = try Data(contentsOf: url)
            for address in realAddresses(inFile: data) {
                found.append("\(file): \(address)")
            }
        }
        #expect(found == [], "Endereços fora de example.com, example.org e .test")
    }
}
