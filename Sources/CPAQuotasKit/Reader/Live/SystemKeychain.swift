import Foundation
import Security
import Synchronization

/// O Keychain verdadeiro: as chaves de gestão dos pools, lidas do único item que o
/// script das chaves guarda. Só o ponto de entrada o cria; os testes do leitor
/// trocam-no por um falso.
///
/// O leitor pergunta pelas chaves em cada leitura. Ler o conteúdo do item pode
/// fazer o macOS mostrar o seu pedido de acesso, por isso o conteúdo só se lê
/// quando o item muda: pergunta-se primeiro pela hora da última alteração, que
/// não é segredo e não pede acesso. Um acesso recusado também fica assim até o
/// item mudar ou a app arrancar outra vez, para o pedido não voltar de 2 em 2
/// minutos.
public final class SystemKeychain: ManagementKeychain {
    private let item: any KeychainItem
    /// O que se leu do item, e a hora da alteração a que se leu.
    private let lastRead = Mutex<(modifiedAt: Date, keys: [Pool: ManagementKey])?>(nil)

    /// Sobre o item verdadeiro do Keychain.
    public convenience init() {
        self.init(item: StoredKeychainItem())
    }

    init(item: any KeychainItem) {
        self.item = item
    }

    public func managementKeys() -> [Pool: ManagementKey] {
        lastRead.withLock { lastRead in
            guard let modifiedAt = item.modificationDate() else {
                lastRead = nil
                return [:]
            }
            if let lastRead, lastRead.modifiedAt == modifiedAt { return lastRead.keys }
            switch item.content() {
            case .data(let data):
                let keys = ManagementKeysItem.keys(in: data)
                lastRead = (modifiedAt, keys)
                return keys
            case .denied:
                lastRead = (modifiedAt, [:])
                return [:]
            case .failed:
                // Uma falha que não é uma recusa pode passar: tenta-se na leitura seguinte.
                lastRead = nil
                return [:]
            }
        }
    }
}

/// O único item do Keychain da app, e a forma do seu conteúdo.
///
/// O conteúdo é uma linha de texto com uma entrada por pool, separadas por um
/// espaço: `personal=<chave> work=<chave> studio=<chave>`. Um pool sem
/// chave não vem, and neither does a pool outside the active catalog. O script das chaves só aceita chaves em ASCII visível e sem
/// espaços, por isso não há nada a escapar.
public enum ManagementKeysItem {
    /// O serviço do item: o identificador da app.
    public static let service = "org.cpa-management.quotas"
    /// A conta do item. É um nome fixo: o item é um só.
    public static let account = "management-keys"

    /// As chaves que o conteúdo do item traz.
    static func keys(in data: Data) -> [Pool: ManagementKey] {
        var keys: [Pool: ManagementKey] = [:]
        for entry in String(decoding: data, as: UTF8.self).split(whereSeparator: \.isWhitespace) {
            // A chave pode ter sinais de igual: o nome do pool acaba no primeiro.
            guard let equals = entry.firstIndex(of: "=") else { continue }
            let name = entry[..<equals]
            let value = entry[entry.index(after: equals)...]
            guard !value.isEmpty, let pool = Pool.allCases.first(where: { $0.id == name }) else {
                continue
            }
            keys[pool] = ManagementKey(String(value))
        }
        return keys
    }
}

/// O item do Keychain, tal como o adaptador o vê. Não é uma costura da app: a
/// costura é o Keychain. Serve para a regra de quando se lê o conteúdo se poder
/// testar sem o Keychain verdadeiro.
protocol KeychainItem: Sendable {
    /// A hora da última alteração do item; `nil` quando não há item. Não pede acesso.
    func modificationDate() -> Date?
    /// O conteúdo do item. Pode fazer o macOS mostrar o seu pedido de acesso.
    func content() -> KeychainItemContent
}

enum KeychainItemContent: Sendable {
    case data(Data)
    /// Quem usa o Mac recusou o acesso, ou não o pôde dar.
    case denied
    case failed
}

/// O item verdadeiro: uma palavra-passe genérica com o serviço e a conta da app.
private struct StoredKeychainItem: KeychainItem {
    private var query: [CFString: Any] {
        [
            kSecClass: kSecClassGenericPassword,
            kSecAttrService: ManagementKeysItem.service,
            kSecAttrAccount: ManagementKeysItem.account,
            kSecMatchLimit: kSecMatchLimitOne,
        ]
    }

    func modificationDate() -> Date? {
        var query = query
        query[kSecReturnAttributes] = true
        var found: CFTypeRef?
        guard SecItemCopyMatching(query as CFDictionary, &found) == errSecSuccess,
            let attributes = found as? [CFString: Any]
        else { return nil }
        // Um item sem essa hora lê-se como se tivesse sempre a mesma.
        return attributes[kSecAttrModificationDate] as? Date ?? .distantPast
    }

    func content() -> KeychainItemContent {
        var query = query
        query[kSecReturnData] = true
        var found: CFTypeRef?
        switch SecItemCopyMatching(query as CFDictionary, &found) {
        case errSecSuccess:
            guard let data = found as? Data else { return .failed }
            return .data(data)
        case errSecUserCanceled, errSecAuthFailed:
            return .denied
        default:
            return .failed
        }
    }
}
