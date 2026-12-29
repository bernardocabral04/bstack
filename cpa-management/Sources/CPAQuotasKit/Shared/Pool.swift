import Synchronization

/// A configured CPA service, identified by the name the CLI gives it.
///
/// `id` is what the settings file, the Keychain item, the change log, the
/// notification memory and the account hashes store: it never changes form.
/// Two pools are the same pool when they have the same `id`.
public struct Pool: Hashable, Sendable {
    /// The stable lower-case name: `[a-z][a-z0-9-]*`.
    public let id: String

    /// The name as the interface writes it: "personal" is "Personal".
    public var name: String { id.prefix(1).uppercased() + id.dropFirst() }

    /// `nil` when the name is not one the CLI accepts. A valid pool may still be
    /// missing from the active catalog: persisted state can name a removed pool.
    public init?(id: String) {
        guard Self.isValid(id) else { return nil }
        self.id = id
    }

    private init(example id: String) {
        self.id = id
    }

    private static func isValid(_ id: String) -> Bool {
        let letters = UInt8(ascii: "a")...UInt8(ascii: "z")
        let digits = UInt8(ascii: "0")...UInt8(ascii: "9")
        guard let first = id.utf8.first, letters.contains(first) else { return false }
        return id.utf8.allSatisfy { letters.contains($0) || digits.contains($0) || $0 == UInt8(ascii: "-") }
    }
}

extension Pool {
    // The example pools of the sample data and of the rehearsal.
    public static let personal = Pool(example: "personal")
    public static let work = Pool(example: "work")
    public static let studio = Pool(example: "studio")
    public static let examples: [Pool] = [.personal, .work, .studio]

    /// The active pools, in the fixed order in which they are shown. The examples
    /// until `configure` is called, which only the live app does.
    public static var allCases: [Pool] { scopedCatalog ?? catalog.pools }

    /// Sets the active pools. Only the entry point calls it, once, before
    /// anything reads a pool. An empty list is a valid catalog: nothing is asked.
    /// - Returns: `false`, with the catalog unchanged, when it was already set or
    ///   when a pool is repeated.
    @discardableResult
    public static func configure(_ pools: [Pool]) -> Bool { catalog.set(pools) }

    private static let catalog = PoolCatalog()

    /// The catalog of one test, for the tasks it starts. The app never sets it.
    @TaskLocal static var scopedCatalog: [Pool]?
}

/// The active pools of the process: they can be set once.
final class PoolCatalog: Sendable {
    private let configured = Mutex<[Pool]?>(nil)

    var pools: [Pool] { configured.withLock { $0 } ?? Pool.examples }

    func set(_ pools: [Pool]) -> Bool {
        guard Set(pools).count == pools.count else { return false }
        return configured.withLock { configured in
            guard configured == nil else { return false }
            configured = pools
            return true
        }
    }
}

/// O provider de uma conta. A ordem dos casos é a ordem em que os providers
/// se mostram dentro de um pool.
public enum Provider: CaseIterable, Hashable, Sendable {
    case claude
    case codex

    /// O nome do provider tal como a interface o escreve.
    public var name: String {
        switch self {
        case .claude: "Claude"
        case .codex: "Codex"
        }
    }
}
