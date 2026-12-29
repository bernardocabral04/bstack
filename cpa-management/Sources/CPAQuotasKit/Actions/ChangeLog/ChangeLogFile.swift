import Foundation

/// O registo de alterações em disco: um ficheiro na pasta da app, só legível
/// pelo dono, com as últimas 100 ações.
///
/// Recebe a pasta onde escreve: a pasta da app, a do ensaio ou, nos testes, uma
/// pasta falsa. Cada escrita troca o ficheiro inteiro de uma vez, por isso uma
/// app fechada a meio nunca deixa um registo cortado.
///
/// O ficheiro é JSON: `{"entries": [...]}`, da ação mais antiga para a mais
/// recente. Cada ação tem `id`, `time` (segundos desde 1970), `pool`,
/// `provider`, `action`, `accounts` (cada uma com `maskedAddress`,
/// `identityHash`, `before` e `after`, e nestes `disabled` e `priority` quando a
/// ação os muda) e, depois de fechada, `outcome` com `result` e `time`. Uma ação
/// sem `outcome` que não seja `reauthenticate` é uma ação interrompida.
public struct ChangeLogFile: ChangeLog {
    /// O nome do ficheiro na pasta da app.
    public static let fileName = "change-log.json"
    /// Quantas ações ficam: as últimas.
    public static let limit = 100

    private let folder: URL

    public init(folder: URL) {
        self.folder = folder
    }

    private var file: URL { folder.appendingPathComponent(Self.fileName, isDirectory: false) }

    public func record(_ entry: ChangeLogEntry) throws {
        var entries = try entries()
        entries.append(entry)
        try write(entries.suffix(Self.limit))
    }

    public func recordOutcome(_ outcome: ChangeLogOutcome, of id: ChangeLogEntry.ID) throws {
        var entries = try entries()
        guard let index = entries.lastIndex(where: { $0.id == id }) else { throw ChangeLogError.unknownEntry }
        entries[index].outcome = outcome
        try write(entries)
    }

    public func entries() throws -> [ChangeLogEntry] {
        guard FileManager.default.fileExists(atPath: file.path) else { return [] }
        do {
            let stored = try JSONDecoder().decode(StoredLog.self, from: Data(contentsOf: file))
            return try stored.entries.map { try $0.entry() }
        } catch {
            throw ChangeLogError.unreadable
        }
    }

    /// Escreve o registo inteiro num ficheiro ao lado, já só do dono, e põe-no no
    /// lugar do anterior de uma vez.
    private func write(_ entries: some Sequence<ChangeLogEntry>) throws {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        let data = try encoder.encode(StoredLog(entries: entries.map(StoredEntry.init)))

        let manager = FileManager.default
        if !manager.fileExists(atPath: folder.path) {
            try manager.createDirectory(
                at: folder, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        }
        let draft = folder.appendingPathComponent(".\(Self.fileName).draft", isDirectory: false)
        // Um rascunho que tenha sobrado de uma escrita interrompida não vale nada.
        try? manager.removeItem(at: draft)
        let descriptor = open(draft.path, O_WRONLY | O_CREAT | O_EXCL, 0o600)
        guard descriptor >= 0 else { throw Self.posixError() }
        do {
            let handle = FileHandle(fileDescriptor: descriptor, closeOnDealloc: true)
            // A máscara do processo só tira permissões; isto garante as do dono.
            guard fchmod(descriptor, 0o600) == 0 else { throw Self.posixError() }
            try handle.write(contentsOf: data)
            // A intenção tem de estar em disco antes do primeiro pedido de escrita:
            // pede-se ao disco que a grave mesmo, e, onde ele não o sabe fazer,
            // fica a garantia do sistema de ficheiros.
            if fcntl(descriptor, F_FULLFSYNC) != 0 { try handle.synchronize() }
            try handle.close()
            guard rename(draft.path, file.path) == 0 else { throw Self.posixError() }
            Self.synchronize(folder)
        } catch {
            try? manager.removeItem(at: draft)
            throw error
        }
    }

    /// Pede ao disco que grave a troca do ficheiro na pasta. Se não der, o registo
    /// já está escrito: fica só sem essa garantia contra uma falha de energia.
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

// A forma do ficheiro. É própria do registo: os nomes que ficam em disco são
// fixos, e mudar um deles deixa de ler os registos já escritos.

private struct StoredLog: Codable {
    var entries: [StoredEntry]
}

private struct StoredEntry: Codable {
    var id: UUID
    var time: Double
    var pool: String
    var provider: String
    var action: String
    var accounts: [StoredAccount]
    var outcome: StoredOutcome?

    init(_ entry: ChangeLogEntry) {
        id = entry.id
        time = entry.time.timeIntervalSince1970
        pool = entry.pool.id
        provider = Self.key(of: entry.provider)
        action = entry.action.rawValue
        accounts = entry.accounts.map(StoredAccount.init)
        outcome = entry.outcome.map(StoredOutcome.init)
    }

    /// A ação que o ficheiro diz. Um valor que esta versão não conhece é um
    /// registo que não se consegue ler, nunca uma ação a menos. A pool that was
    /// removed from the settings is still a known value: its history stays.
    func entry() throws -> ChangeLogEntry {
        guard let pool = Pool(id: pool),
            let provider = Provider.allCases.first(where: { Self.key(of: $0) == provider }),
            let action = ChangeLogAction(rawValue: action)
        else { throw ChangeLogError.unreadable }
        return ChangeLogEntry(
            id: id,
            time: Date(timeIntervalSince1970: time),
            pool: pool,
            provider: provider,
            action: action,
            accounts: accounts.map(\.account),
            outcome: try outcome.map { try $0.outcome() }
        )
    }

    private static func key(of provider: Provider) -> String {
        switch provider {
        case .claude: "claude"
        case .codex: "codex"
        }
    }
}

private struct StoredAccount: Codable {
    var maskedAddress: String
    var identityHash: String
    var before: StoredFields
    var after: StoredFields

    init(_ account: ChangeLogAccount) {
        maskedAddress = account.maskedAddress
        identityHash = account.identityHash.hex
        before = StoredFields(account.before)
        after = StoredFields(account.after)
    }

    var account: ChangeLogAccount {
        ChangeLogAccount(
            maskedAddress: maskedAddress,
            identityHash: AccountHash(hex: identityHash),
            before: before.fields,
            after: after.fields
        )
    }
}

private struct StoredFields: Codable {
    var disabled: Bool?
    var priority: Int?

    init(_ fields: ChangeLogFields) {
        disabled = fields.disabled
        priority = fields.priority
    }

    var fields: ChangeLogFields { ChangeLogFields(disabled: disabled, priority: priority) }
}

private struct StoredOutcome: Codable {
    var result: String
    var time: Double

    init(_ outcome: ChangeLogOutcome) {
        result = outcome.result.rawValue
        time = outcome.time.timeIntervalSince1970
    }

    func outcome() throws -> ChangeLogOutcome {
        guard let result = ChangeLogOutcome.Result(rawValue: result) else { throw ChangeLogError.unreadable }
        return ChangeLogOutcome(result, at: Date(timeIntervalSince1970: time))
    }
}
