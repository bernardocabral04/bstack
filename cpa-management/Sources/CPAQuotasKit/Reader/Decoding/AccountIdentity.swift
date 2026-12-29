import CryptoKit
import Foundation

/// O hash que identifica uma conta num pool fora da memória da app.
enum AccountIdentity {
    /// O SHA-256, em hexadecimal, de pool, provider e `name` da credencial, um por
    /// linha. O pool e o provider vêm primeiro e têm nomes fixos, por isso duas
    /// contas diferentes nunca dão o mesmo texto.
    static func hash(pool: Pool, provider: Provider, credentialName: String) -> AccountHash {
        let text = "\(pool.id)\n\(key(of: provider))\n\(credentialName)"
        let digest = SHA256.hash(data: Data(text.utf8))
        return AccountHash(hex: digest.map { String(format: "%02x", $0) }.joined())
    }

    // Os nomes que entram no hash são fixos: mudar um deles muda todos os hashes
    // já guardados em disco.

    private static func key(of provider: Provider) -> String {
        switch provider {
        case .claude: "claude"
        case .codex: "codex"
        }
    }
}
