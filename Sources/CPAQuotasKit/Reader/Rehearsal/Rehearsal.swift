import Foundation

/// O ensaio (`--rehearsal <pasta>`, ADR 0016): a pasta do ensaio troca de uma
/// vez a pasta da app e o Keychain.
///
/// - A pasta do ensaio faz de pasta da app: as definições leem-se dela, e quem
///   monta a app escreve nela o registo de alterações e a memória dos avisos.
/// - As chaves são as fictícias que o servidor de gestão falso escreve nas
///   definições da pasta do ensaio. O Keychain nunca é lido.
/// - Só conta um pool em `127.0.0.1`: um ficheiro de definições errado não leva
///   o ensaio a um pool.
///
/// Só o ponto de entrada o cria. A regra de uma chave nunca ir para um ficheiro
/// fala das chaves de gestão dos pools: as do ensaio só valem no servidor falso.
public struct Rehearsal: Sendable {
    /// O único endereço que o ensaio aceita: o servidor de gestão falso escuta só aí.
    public static let address = "127.0.0.1"

    /// A pasta do ensaio, que faz de pasta da app.
    public let appFolder: AppFolder
    /// O disco deixou ler o caminho dado em `init(path:from:)` até ao fim. Sem
    /// isso, quem monta a app recusa a pasta antes de a conferir. `init(folder:)`
    /// não lê o disco, e fica `true`.
    public let isReadableOnDisk: Bool

    public init(folder: URL) {
        self.init(folder: folder, isReadableOnDisk: true)
    }

    private init(folder: URL, isReadableOnDisk: Bool) {
        appFolder = AppFolder(folder)
        self.isReadableOnDisk = isReadableOnDisk
    }

    /// A pasta dada no argumento de arranque, tal como o disco a lê: um caminho
    /// relativo conta a partir da pasta onde a app arrancou, os atalhos trocam-se
    /// pelo destino e cada «..» sobe a partir de onde o caminho chegou no disco.
    /// É esta pasta que o ensaio usa, e a mesma que `isInside(_:)` confere.
    /// Quando o disco não deixa ler o caminho até ao fim (um ciclo de atalhos,
    /// uma cadeia longa, sem permissão, um nome que não é pasta ou comprido
    /// demais), fica o caminho como foi escrito, `isReadableOnDisk` fica
    /// `false`, e `isInside(_:)` também o recusa.
    public init(path: String, from currentFolder: URL) {
        // Junta-se como texto: um URL relativo dobrava os «..» antes do disco.
        let given = path.hasPrefix("/") ? path : currentFolder.path + "/" + path
        let physical = PhysicalPath(path: given)
        self.init(
            folder: physical?.url ?? URL(filePath: given, directoryHint: .isDirectory),
            isReadableOnDisk: physical != nil)
    }

    /// A pasta do ensaio é a pasta da app dada, ou fica dentro dela. Um ensaio aí
    /// lia e escrevia o que a app guardou neste Mac: quem monta a app recusa-o.
    ///
    /// Compara pastas pela identidade no disco (dispositivo e inode), e não pelo
    /// texto do caminho: outro caminho para a mesma pasta, por um atalho, por um
    /// atalho do sistema como `/System/Volumes/Data` ou com outras maiúsculas, é a
    /// mesma pasta. Sobe da pasta mais funda do ensaio que existe até `/`: se uma
    /// delas é a pasta da app, o ensaio fica dentro dela. Com a pasta da app ainda
    /// por criar, compara com a sua pasta mais funda que existe, seguida dos nomes
    /// que lhe faltam.
    ///
    /// Sem caminho no disco para uma das duas pastas, ou sem identidade para uma
    /// pasta a comparar, não se arrisca: conta como dentro.
    public func isInside(_ folder: AppFolder) -> Bool {
        guard let app = PhysicalPath(folder.url), let rehearsal = PhysicalPath(appFolder.url),
            let appIdentity = PhysicalPath.identity(of: app.existing)
        else { return true }
        let missing = app.rest.map(Self.comparableName)
        return rehearsal.ancestors.contains { ancestor in
            guard let identity = PhysicalPath.identity(of: ancestor.path) else { return true }
            return identity == appIdentity && ancestor.below.map(Self.comparableName).starts(with: missing)
        }
    }

    /// Um nome que ainda não existe, para comparar como o disco do Mac compara:
    /// sem distinguir maiúsculas nem a forma dos acentos. Dobra as maiúsculas
    /// como o Unicode as dobra, e não só para minúsculas: o «ſ» conta como «s».
    private static func comparableName(_ name: String) -> String {
        name.precomposedStringWithCanonicalMapping.folding(options: .caseInsensitive, locale: nil)
    }

    /// Onde está cada pool: as definições da pasta do ensaio, só em `127.0.0.1`.
    public var settings: RehearsalSettings { RehearsalSettings(folder: appFolder) }

    /// As chaves fictícias das definições da pasta do ensaio.
    public var keychain: RehearsalKeychain { RehearsalKeychain(folder: appFolder) }
}

/// As definições do ensaio: as do ficheiro de definições da pasta do ensaio, sem
/// os pools cujo endereço não seja `127.0.0.1`. Um pool recusado fica sem
/// endereço, e o transporte não tem para onde lhe pedir.
public struct RehearsalSettings: PoolSettings {
    private let file: SettingsFile

    public init(folder: AppFolder) {
        file = SettingsFile(folder: folder)
    }

    public func endpoints() -> [Pool: PoolEndpoint] {
        file.endpoints().filter { $0.value.address == Rehearsal.address }
    }
}

/// As chaves do ensaio: a chave fictícia de cada pool, no campo `key` da sua
/// entrada no ficheiro de definições da pasta do ensaio. Lê o ficheiro de cada
/// vez que o leitor pergunta: o servidor falso escreve-o de novo a cada arranque.
/// Um pool sem chave, ou com uma vazia, não vem.
public struct RehearsalKeychain: ManagementKeychain {
    private let file: URL

    public init(folder: AppFolder) {
        file = folder.settingsFile
    }

    public func managementKeys() -> [Pool: ManagementKey] {
        guard let data = try? Data(contentsOf: file),
            let entries = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { return [:] }
        var keys: [Pool: ManagementKey] = [:]
        for pool in Pool.allCases {
            guard let entry = entries[pool.id] as? [String: Any],
                let key = entry["key"] as? String, !key.isEmpty
            else { continue }
            keys[pool] = ManagementKey(key)
        }
        return keys
    }
}
