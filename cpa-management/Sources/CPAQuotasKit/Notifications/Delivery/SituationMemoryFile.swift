import Foundation

/// A memória dos avisos em disco: um ficheiro na pasta da app, só legível pelo
/// dono, com o que a app já avisou.
///
/// Recebe a pasta onde escreve: a pasta da app, a do ensaio ou, nos testes, uma
/// pasta falsa. Cada gravação troca o ficheiro inteiro de uma vez, por isso uma
/// app fechada a meio nunca deixa uma memória cortada.
///
/// O ficheiro é JSON: `{"entries": [...]}`, pela ordem dos hashes. Cada situação
/// tem `hash`, `mark` (`seenOnce`, `notified`, `named`, `noticeKept`,
/// `notifiedThreshold` ou `withdrawn`) e, conforme a marca: `threshold`
/// (`attention` ou `critical`) e `holdsNotice` num limiar de quota; `pool`, o do
/// aviso que a nomeia, em `named` e em `withdrawn`; e `forgetAt` (segundos desde
/// 1970) quando a situação tem hora de se esquecer. Não tem endereços, nomes de
/// modelos nem percentagens.
public struct SituationMemoryFile: Sendable {
    /// O nome do ficheiro na pasta da app.
    public static let fileName = "notification-memory.json"

    private let folder: URL

    public init(folder: URL) {
        self.folder = folder
    }

    private var file: URL { folder.appendingPathComponent(Self.fileName, isDirectory: false) }

    /// O que a app já avisou. `nil` é a falta de memória: o ficheiro não existe
    /// ou não se consegue ler, e a consulta seguinte é o ponto de partida.
    public func load() -> SituationMemory? {
        guard let data = try? Data(contentsOf: file),
            let stored = try? JSONDecoder().decode(StoredMemory.self, from: data)
        else { return nil }
        var entries: [SituationHash: SituationMemory.Entry] = [:]
        for stored in stored.entries {
            // Um valor que esta versão não conhece é um ficheiro que não se
            // consegue ler, nunca uma situação a menos.
            guard let entry = stored.entry else { return nil }
            entries[SituationHash(hex: stored.hash)] = entry
        }
        return SituationMemory(entries: entries)
    }

    /// Grava a memória inteira num ficheiro ao lado, já só do dono, e põe-no no
    /// lugar do anterior de uma vez. Um ficheiro ilegível que lá esteja é substituído.
    public func save(_ memory: SituationMemory) throws {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        let stored = memory.entries.sorted { $0.key.hex < $1.key.hex }.map(StoredEntry.init)
        let data = try encoder.encode(StoredMemory(entries: stored))

        let manager = FileManager.default
        if !manager.fileExists(atPath: folder.path) {
            try manager.createDirectory(
                at: folder, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        }
        let draft = folder.appendingPathComponent(".\(Self.fileName).draft", isDirectory: false)
        // Um rascunho que tenha sobrado de uma gravação interrompida não vale nada.
        try? manager.removeItem(at: draft)
        let descriptor = open(draft.path, O_WRONLY | O_CREAT | O_EXCL, 0o600)
        guard descriptor >= 0 else { throw Self.posixError() }
        do {
            let handle = FileHandle(fileDescriptor: descriptor, closeOnDealloc: true)
            // A máscara do processo só tira permissões; isto garante as do dono.
            guard fchmod(descriptor, 0o600) == 0 else { throw Self.posixError() }
            try handle.write(contentsOf: data)
            // A memória tem de estar em disco antes do envio: pede-se ao disco que
            // a grave mesmo, e, onde ele não o sabe fazer, fica a garantia do
            // sistema de ficheiros.
            if fcntl(descriptor, F_FULLFSYNC) != 0 { try handle.synchronize() }
            try handle.close()
            guard rename(draft.path, file.path) == 0 else { throw Self.posixError() }
            Self.synchronize(folder)
        } catch {
            try? manager.removeItem(at: draft)
            throw error
        }
    }

    /// Pede ao disco que grave a troca do ficheiro na pasta. Se não der, a memória
    /// já está escrita: fica só sem essa garantia contra uma falha de energia.
    private static func synchronize(_ folder: URL) {
        let descriptor = open(folder.path, O_RDONLY)
        guard descriptor >= 0 else { return }
        _ = fcntl(descriptor, F_FULLFSYNC)
        close(descriptor)
    }

    private static func posixError() -> POSIXError {
        POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO)
    }
}

// A forma do ficheiro. É própria da memória em disco: os nomes que lá ficam são
// fixos, e mudar um deles deixa de ler a memória já gravada.

private struct StoredMemory: Codable {
    var entries: [StoredEntry]
}

private struct StoredEntry: Codable {
    var hash: String
    var mark: String
    var threshold: String?
    var holdsNotice: Bool?
    var pool: String?
    var forgetAt: Double?

    init(_ element: (key: SituationHash, value: SituationMemory.Entry)) {
        hash = element.key.hex
        forgetAt = element.value.forgetAt?.timeIntervalSince1970
        switch element.value.mark {
        case .seenOnce:
            mark = "seenOnce"
        case .notified:
            mark = "notified"
        case .named(let holder):
            mark = "named"
            pool = holder.id
        case .noticeKept:
            mark = "noticeKept"
        case .notifiedThreshold(let notified, let holds):
            mark = "notifiedThreshold"
            threshold = Self.key(of: notified)
            holdsNotice = holds
        case .withdrawn(let holder):
            mark = "withdrawn"
            pool = holder?.id
        }
    }

    /// A situação que o ficheiro diz; `nil` quando traz um valor que esta versão
    /// não conhece, ou lhe falta um que a marca pede.
    var entry: SituationMemory.Entry? {
        let stored: SituationMemory.Mark
        switch mark {
        case "seenOnce":
            stored = .seenOnce
        case "notified":
            stored = .notified
        case "named":
            guard let holder = namedPool else { return nil }
            stored = .named(by: holder)
        case "noticeKept":
            stored = .noticeKept
        case "notifiedThreshold":
            guard let notified = QuotaThreshold.allCases.first(where: { Self.key(of: $0) == threshold }),
                let holdsNotice
            else { return nil }
            stored = .notifiedThreshold(notified, holdsNotice: holdsNotice)
        case "withdrawn":
            // Sem pool, o aviso que a nomeava já saiu.
            guard pool == nil || namedPool != nil else { return nil }
            stored = .withdrawn(namedBy: namedPool)
        default:
            return nil
        }
        return SituationMemory.Entry(mark: stored, forgetAt: forgetAt.map(Date.init(timeIntervalSince1970:)))
    }

    /// Also a pool that was removed from the settings: the rules end its notices.
    private var namedPool: Pool? { pool.flatMap(Pool.init(id:)) }

    private static func key(of threshold: QuotaThreshold) -> String {
        switch threshold {
        case .attention: "attention"
        case .critical: "critical"
        }
    }
}
