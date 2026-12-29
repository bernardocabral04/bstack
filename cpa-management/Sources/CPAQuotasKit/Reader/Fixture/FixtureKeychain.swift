import CryptoKit
import Foundation

/// O Keychain dos dados fictícios: uma chave inventada por pool, para o leitor
/// pedir todos ao ficheiro. O Keychain verdadeiro nunca é lido nesse modo, e
/// estas chaves não abrem nada: o transporte dos dados fictícios nem as lê.
///
/// A chave sai do conteúdo do ficheiro, lido de cada vez que o leitor pergunta
/// por ela. O leitor não repete uma chave rejeitada enquanto ela for a guardada:
/// com a chave a mudar com o ficheiro, um pool que deu um 401 volta a ser lido
/// na consulta a seguir a o ficheiro mudar. Um ficheiro que não se consegue ler
/// dá uma chave fixa.
public struct FixtureKeychain: ManagementKeychain {
    private let file: URL

    /// - Parameter file: o ficheiro de dados fictícios.
    public init(file: URL) {
        self.file = file
    }

    public func managementKeys() -> [Pool: ManagementKey] {
        var name = "sample-data"
        if let content = try? Data(contentsOf: file) {
            name += "-" + SHA256.hash(data: content).map { String(format: "%02x", $0) }.joined()
        }
        let key = ManagementKey(name)
        return Dictionary(uniqueKeysWithValues: Pool.allCases.map { ($0, key) })
    }
}
