import CPAQuotasKit
import Foundation

/// O que o ponto de entrada decide pelos argumentos de arranque: a pasta da
/// app, onde fica a memória dos avisos, as marcas dos dados fictícios e se as
/// ações com efeito correm.
///
/// - Sem argumentos: a pasta da app em `~/Library`, com a memória nela.
/// - Com `--fixture`: as marcas, a memória só em memória e as ações desligadas;
///   a app não escreve nada em disco.
/// - Com `--rehearsal <pasta>` (ADR 0016): a pasta do ensaio faz de pasta da
///   app e guarda a memória; as marcas e as ações ficam ligadas. As marcas não
///   dependem da memória.
struct LaunchMode: Equatable {
    /// A pasta da app: as definições e o registo de alterações.
    let appFolder: AppFolder
    /// A pasta da memória dos avisos; `nil` quando ela fica só em memória.
    let memoryFolder: AppFolder?
    /// O painel e os avisos levam as marcas dos dados fictícios: no ensaio,
    /// também, com as ações ligadas.
    let showsSampleMarks: Bool
    /// As ações com efeito correm.
    let actionsRun: Bool

    /// - Parameters:
    ///   - home: a pasta pessoal, onde fica a pasta da app.
    ///   - currentFolder: a pasta onde a app arrancou; um caminho relativo de
    ///     `--rehearsal` conta a partir dela.
    /// - Throws: `.rehearsalUnreadable` quando o disco não deixa ler o caminho
    ///   da pasta do ensaio até ao fim; `.rehearsalInAppFolder` quando ela é a
    ///   pasta da app, ou fica dentro dela: o ensaio não chega ao que a app guardou.
    ///   A pasta da app da Fleet recusa-se da mesma maneira.
    init(_ arguments: LaunchArguments, home: URL, currentFolder: URL) throws(LaunchModeError) {
        let library = AppFolder.inLibrary(of: home)
        if let path = arguments.rehearsal {
            let rehearsal = Rehearsal(path: path, from: currentFolder)
            guard rehearsal.isReadableOnDisk else { throw .rehearsalUnreadable }
            guard !rehearsal.isInside(library), !rehearsal.isInside(.fleetInLibrary(of: home)) else {
                throw .rehearsalInAppFolder
            }
            appFolder = rehearsal.appFolder
        } else {
            appFolder = library
        }
        let isFixture = arguments.fixture != nil
        memoryFolder = isFixture ? nil : appFolder
        showsSampleMarks = isFixture || arguments.rehearsal != nil
        actionsRun = !isFixture
    }
}

/// Porque é que a app recusa arrancar pelo que os argumentos pedem.
enum LaunchModeError: Error, Equatable {
    /// O disco não deixa ler o caminho da pasta do ensaio até ao fim: um ciclo
    /// de atalhos, uma cadeia longa, sem permissão, um nome que não é pasta ou
    /// comprido demais. Diz-se como o servidor de gestão falso diz em `--folder`.
    case rehearsalUnreadable
    /// A pasta do ensaio é a pasta da app, ou fica dentro dela.
    case rehearsalInAppFolder

    /// O que a app escreve antes de sair.
    var message: String {
        switch self {
        case .rehearsalUnreadable:
            "--rehearsal cannot be read on disk: a loop of links, too many links or no permission"
        case .rehearsalInAppFolder: "--rehearsal cannot use the app's folder"
        }
    }
}

/// O modo do ensaio (`--rehearsal <pasta>`, ADR 0016): a app montada, o mesmo
/// binário, contra o servidor de gestão falso deste Mac.
///
/// Troca de uma vez a pasta da app e o Keychain pela pasta do ensaio: as
/// definições e as chaves fictícias leem-se dela, e o registo de alterações e a
/// memória dos avisos escrevem-se nela. A pasta da app em `~/Library` não se lê
/// nem se escreve, o Keychain nunca é lido, e um pool com outro endereço que não
/// `127.0.0.1` não recebe nenhum pedido. As ações com efeito ficam ligadas; o
/// painel e os avisos levam as marcas dos dados fictícios.
@MainActor
enum RehearsalMode {
    /// O leitor sobre o servidor de gestão falso: o da loja e o das ações.
    /// - Parameters:
    ///   - folder: a pasta do ensaio.
    ///   - log: o registo da leitura, que diz se o macOS travou o HTTP simples
    ///     para `127.0.0.1` (facto 28).
    static func makeReader(folder: AppFolder, log: ReaderLog) -> ManagementReader {
        let rehearsal = Rehearsal(folder: folder.url)
        let transport = URLSessionTransport(
            settings: rehearsal.settings, onSecurityPolicyBlock: { log.problem(.plainHTTPBlocked($0)) },
            onUntrustedServer: { log.problem(.untrustedServer($0)) })
        return ManagementReader(transport: transport, keychain: rehearsal.keychain)
    }
}
