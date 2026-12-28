/// Os argumentos de arranque: três de desenvolvimento e o da desinstalação. Só o
/// ponto de entrada os lê, antes de abrir a interface; o LaunchAgent não passa nenhum.
struct LaunchArguments: Equatable {
    /// `--verify-contract`: a verificação do contrato.
    var verifyContract = false
    /// `--fixture <ficheiro>`: os dados fictícios.
    var fixture: String?
    /// `--rehearsal <pasta>`: o ensaio.
    var rehearsal: String?
    /// `--withdraw-notifications`: a desinstalação retira os avisos que a app
    /// deixou no Notification Center, o que só a própria app pode fazer.
    var withdrawNotifications = false

    /// Lê os argumentos, sem o nome do executável. Recusa `--rehearsal` com
    /// `--fixture`, `--withdraw-notifications` com qualquer outro modo, um
    /// argumento sem o seu valor e tudo o que não conhece: um nome mal escrito
    /// não pode deixar a app arrancar contra os pools reais. Só passa,
    /// com o seu valor, o que o macOS aceita de qualquer app (`-NS…` e `-Apple…`,
    /// como `-AppleLanguages (pt)`). Um argumento que começa por `-` nunca é o
    /// valor de um desses: lê-se sempre como argumento.
    init(_ arguments: some Sequence<String>) throws(LaunchArgumentsError) {
        var rest = Array(arguments)[...]
        while let argument = rest.popFirst() {
            switch argument {
            case "--verify-contract":
                verifyContract = true
            case "--withdraw-notifications":
                withdrawNotifications = true
            case "--fixture":
                guard let file = rest.popFirst(), !file.hasPrefix("-") else {
                    throw .missingValue(argument: argument, value: "file")
                }
                fixture = file
            case "--rehearsal":
                guard let folder = rest.popFirst(), !folder.hasPrefix("-") else {
                    throw .missingValue(argument: argument, value: "folder")
                }
                rehearsal = folder
            default:
                guard argument.hasPrefix("-NS") || argument.hasPrefix("-Apple") else {
                    throw .unknown(argument: argument)
                }
                if let value = rest.first, !value.hasPrefix("-") { rest.removeFirst() }
            }
        }
        if rehearsal != nil, fixture != nil { throw .rehearsalWithFixture }
        // A retirada é dos avisos verdadeiros da app instalada, e não abre a
        // interface: não se mistura com nenhum outro modo.
        if withdrawNotifications {
            if fixture != nil { throw .withdrawNotificationsWith(argument: "--fixture") }
            if rehearsal != nil { throw .withdrawNotificationsWith(argument: "--rehearsal") }
            if verifyContract { throw .withdrawNotificationsWith(argument: "--verify-contract") }
        }
    }
}

/// Porque é que a app recusa arrancar.
enum LaunchArgumentsError: Error, Equatable {
    case rehearsalWithFixture
    case withdrawNotificationsWith(argument: String)
    case missingValue(argument: String, value: String)
    case unknown(argument: String)

    /// O que a app escreve antes de sair.
    var message: String {
        switch self {
        case .rehearsalWithFixture:
            "--rehearsal and --fixture cannot be used together"
        case .withdrawNotificationsWith(let argument):
            "--withdraw-notifications and \(argument) cannot be used together"
        case .missingValue(let argument, let value):
            "\(argument) needs a \(value)"
        case .unknown(let argument):
            "Unknown argument \(argument)"
        }
    }
}
