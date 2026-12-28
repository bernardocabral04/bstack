import Foundation

/// A pasta da app: `~/Library/Application Support/CPA Management v3 Quotas/`.
///
/// Tem só três ficheiros: as definições, escritas pelo script das chaves, e o
/// registo de alterações e a memória dos avisos, escritos pela app. Nenhum tem
/// chaves, tokens, endereços completos nem medições. Quem a recebe não sabe onde
/// ela fica: no ensaio é outra pasta que faz de pasta da app, e nos testes uma
/// pasta temporária.
public struct AppFolder: Hashable, Sendable {
    /// O nome da pasta em `Application Support`. O script das chaves e o de
    /// instalação usam o mesmo.
    public static let name = "CPA Management v3 Quotas"
    /// O nome da pasta da app da Fleet, que é outra instalação. Esta app só a
    /// conhece para o ensaio a recusar.
    static let fleetName = "CPA Quotas"
    /// O nome do ficheiro de definições. O script das chaves escreve-o com este nome.
    public static let settingsFileName = "settings.json"

    public let url: URL

    public init(_ url: URL) {
        self.url = url
    }

    /// A pasta da app de quem tem a pasta pessoal dada.
    public static func inLibrary(of home: URL) -> AppFolder {
        inLibrary(of: home, named: name)
    }

    /// A pasta da app da Fleet, de quem tem a pasta pessoal dada.
    public static func fleetInLibrary(of home: URL) -> AppFolder {
        inLibrary(of: home, named: fleetName)
    }

    private static func inLibrary(of home: URL, named name: String) -> AppFolder {
        AppFolder(
            home
                .appending(path: "Library", directoryHint: .isDirectory)
                .appending(path: "Application Support", directoryHint: .isDirectory)
                .appending(path: name, directoryHint: .isDirectory)
        )
    }

    /// O ficheiro de definições: o endereço, a porta, o esquema e a ordem de cada pool.
    public var settingsFile: URL {
        url.appending(path: Self.settingsFileName, directoryHint: .notDirectory)
    }
}
