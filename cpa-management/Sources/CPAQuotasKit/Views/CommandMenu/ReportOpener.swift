import AppKit

/// Quem abre o relatório do CLI de gestão: o adaptador real de «Open Report».
/// Declara-se aqui e só o ponto de entrada o cria.
///
/// Abre, no terminal por omissão do Mac, o ficheiro de comando que está dentro
/// do bundle e que corre o comando de relatório em `~/.local/bin`. Não usa
/// AppleScript, e a app nunca escreve esse ficheiro: quem o põe no bundle é o
/// script de instalação.
public struct ReportOpener: Sendable {
    /// O nome do ficheiro de comando em `CPA Quotas.app/Contents/Resources/`.
    public static let commandFileName = "open-report.command"

    /// O comando de relatório. É o único caminho do CLI de gestão que a app conhece.
    private let reportCommand: URL
    /// O ficheiro de comando do bundle; `nil` quando a app corre fora de um bundle.
    private let commandFile: URL?

    /// - Parameters:
    ///   - home: a pasta pessoal de quem usa o Mac.
    ///   - resources: a pasta de recursos do bundle da app.
    public init(home: URL, resources: URL?) {
        reportCommand =
            home
            .appending(path: ".local", directoryHint: .isDirectory)
            .appending(path: "bin", directoryHint: .isDirectory)
            .appending(path: "cpa-status", directoryHint: .notDirectory)
        commandFile = resources?.appending(path: Self.commandFileName, directoryHint: .notDirectory)
    }

    /// Se o comando de relatório existe e é executável. A app funciona sem ele.
    public var canOpen: Bool {
        var isDirectory: ObjCBool = false
        let path = reportCommand.path(percentEncoded: false)
        guard FileManager.default.fileExists(atPath: path, isDirectory: &isDirectory), !isDirectory.boolValue else {
            return false
        }
        return FileManager.default.isExecutableFile(atPath: path)
    }

    /// Abre o ficheiro de comando com a app que o macOS lhe dá: o terminal por
    /// omissão. Não mostra nada no painel.
    @MainActor
    public func open() {
        guard let commandFile else { return }
        NSWorkspace.shared.open(commandFile)
    }
}
