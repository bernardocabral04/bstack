import Foundation

/// As definições: onde está a API de gestão de cada pool.
///
/// O adaptador real lê o ficheiro de definições da pasta da app; só o ponto de
/// entrada o cria.
public protocol PoolSettings: Sendable {
    /// Onde está cada pool. Um pool sem definições não vem.
    func endpoints() -> [Pool: PoolEndpoint]
}

/// O endereço e a porta da API de gestão de um pool, na rede privada. Não são
/// segredo, mas são dados da instalação: ficam fora do repositório e do registo
/// da app.
public struct PoolEndpoint: Hashable, Sendable {
    public enum Scheme: String, Hashable, Sendable {
        case http
        /// The system validates the certificate; a failure is never downgraded.
        case https
    }

    /// Um nome ou um endereço IP, sem esquema, porta nem caminho.
    public let address: String
    public let port: Int
    public let scheme: Scheme

    /// `nil` quando o endereço não é só um nome ou um IP, ou a porta não existe.
    public init?(address: String, port: Int, scheme: Scheme = .http) {
        guard (1...65535).contains(port), Self.isHost(address) else { return nil }
        self.address = address
        self.port = port
        self.scheme = scheme
    }

    /// O URL de um pedido a este pool.
    /// - Parameter path: o caminho, a começar por `/`.
    public func url(path: String) -> URL? {
        // Um endereço IPv6 vai entre parênteses retos.
        let host = address.contains(":") ? "[\(address)]" : address
        return URL(string: "\(scheme.rawValue)://\(host):\(port)\(path)")
    }

    /// Só letras, algarismos, pontos, hífenes e, num IPv6, dois pontos. Assim um
    /// ficheiro de definições errado não muda o caminho nem junta credenciais ao
    /// pedido. Um só sinal de dois pontos é um endereço escrito com a porta, e
    /// não um IPv6: a porta tem o seu campo.
    private static func isHost(_ text: String) -> Bool {
        !text.isEmpty
            && text.utf8.count(where: { $0 == UInt8(ascii: ":") }) != 1
            && text.utf8.allSatisfy { byte in
                switch byte {
                case UInt8(ascii: "a")...UInt8(ascii: "z"), UInt8(ascii: "A")...UInt8(ascii: "Z"),
                    UInt8(ascii: "0")...UInt8(ascii: "9"), UInt8(ascii: "."), UInt8(ascii: "-"), UInt8(ascii: ":"):
                    true
                default:
                    false
                }
            }
    }
}

// O que um endereço de pool escreve de si num texto não é o endereço: o registo
// da app não leva endereços.
extension PoolEndpoint: CustomStringConvertible, CustomDebugStringConvertible, CustomReflectable {
    public var description: String { "<pool endpoint>" }
    public var debugDescription: String { description }
    public var customMirror: Mirror { Mirror(self, children: [:], displayStyle: .struct) }
}

/// Why the settings file does not say which pools exist.
public enum PoolSettingsError: Error, Hashable, Sendable {
    /// There is no settings file: the keys script has not run yet.
    case missing
    /// The file cannot be read, or is not a JSON object.
    case unreadable
    /// An entry has a name that is not a pool name. No entry of the file counts:
    /// dropping only that one would hide a pool without saying so.
    case invalidPoolName
}

/// O ficheiro de definições da pasta da app, escrito pelo script das chaves.
///
/// It is a JSON object with one entry per pool, by `Pool.id`:
/// `{"address": String, "port": Int, "scheme": "https"|"http", "order": Int}`.
/// An entry without `scheme` is a legacy one, in plain HTTP. An entry with a
/// value of another shape, `scheme` included, keeps its pool without an endpoint:
/// nothing is sent to it, and it is never assumed to be HTTP.
///
/// The endpoints are read on every request. The pools are read once, on launch
/// (`Pool.configure`): a pool that is added needs the app to start again, and one
/// that is removed stops receiving requests at once. A app nunca o escreve.
public struct SettingsFile: PoolSettings {
    private let file: URL

    public init(folder: AppFolder) {
        file = folder.settingsFile
    }

    /// The configured pools, by `order` and then by `id`. Those without a valid
    /// `order` come last. Among them, the three that a legacy file can have keep
    /// the order they always had, as the keys script also reads them.
    public func pools() throws(PoolSettingsError) -> [Pool] {
        func position(_ pool: Pool, _ order: Int?) -> (Int, Int, String) {
            guard let order else { return (.max, Pool.examples.firstIndex(of: pool) ?? .max, pool.id) }
            return (order, 0, pool.id)
        }
        return try entries()
            .map { pool, entry in (pool, position(pool, entry.order)) }
            .sorted { $0.1 < $1.1 }
            .map(\.0)
    }

    public func endpoints() -> [Pool: PoolEndpoint] {
        guard let entries = try? entries() else { return [:] }
        return entries.compactMapValues(\.endpoint)
    }

    private func entries() throws(PoolSettingsError) -> [Pool: Entry] {
        guard FileManager.default.fileExists(atPath: file.path) else { throw .missing }
        guard let data = try? Data(contentsOf: file),
            let named = try? JSONDecoder().decode([String: Entry].self, from: data)
        else { throw .unreadable }
        var entries: [Pool: Entry] = [:]
        for (name, entry) in named {
            guard let pool = Pool(id: name) else { throw .invalidPoolName }
            entries[pool] = entry
        }
        return entries
    }

    /// A entrada de um pool. Descodificá-la nunca falha: uma entrada com outra
    /// forma perde só o endereço do seu pool.
    private struct Entry: Decodable {
        let endpoint: PoolEndpoint?
        /// `nil` in a legacy entry, or when it is not a position.
        let order: Int?

        private enum CodingKeys: String, CodingKey {
            case address, port, scheme, order
        }

        init(from decoder: Decoder) {
            let fields = try? decoder.container(keyedBy: CodingKeys.self)
            order = fields.flatMap { try? $0.decode(Int.self, forKey: .order) }.flatMap { $0 >= 0 ? $0 : nil }
            endpoint = fields.flatMap(Self.endpoint)
        }

        private static func endpoint(in fields: KeyedDecodingContainer<CodingKeys>) -> PoolEndpoint? {
            guard let address = try? fields.decode(String.self, forKey: .address),
                let port = try? fields.decode(Int.self, forKey: .port)
            else { return nil }
            // Only a missing scheme is a legacy entry: any other value is an error.
            guard fields.contains(.scheme) else { return PoolEndpoint(address: address, port: port) }
            guard let name = try? fields.decode(String.self, forKey: .scheme),
                let scheme = PoolEndpoint.Scheme(rawValue: name)
            else { return nil }
            return PoolEndpoint(address: address, port: port, scheme: scheme)
        }
    }
}
