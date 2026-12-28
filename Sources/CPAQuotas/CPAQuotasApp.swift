import AppKit
import CPAQuotasKit
import SwiftUI

/// O ponto de entrada. Lê os argumentos de arranque antes de abrir a interface
/// (nenhuma outra parte lê argumentos), cria os adaptadores reais e entrega a
/// única cena a quem aloja o painel.
@main
struct CPAQuotasApp: App {
    /// O código de saída de uma linha de comandos errada (`EX_USAGE`).
    private static let usageExitCode: Int32 = 64

    /// A loja de estado. Sem argumentos lê os pools pela API de gestão, com
    /// os adaptadores reais; com `--fixture` lê o ficheiro de dados fictícios; com
    /// `--rehearsal` lê o servidor de gestão falso, com os adaptadores do ensaio.
    private let store: StateStore?
    /// O painel e os avisos levam as marcas dos dados fictícios: com `--fixture`
    /// e no ensaio.
    private let isSampleData: Bool
    private let viewClock: ViewClock
    /// O que os comandos do menu de comandos fazem.
    private let commands: QueryCommands
    /// Os avisos da app: o que o rodapé mostra deles. O resto fica ligado à loja.
    private let notifications: NotificationsWiring
    /// As ações com efeito: o que o menu da conta faz. O resto fica ligado à loja.
    private let actions: ActionsWiring
    /// O separador escolhido no painel, entre aberturas e entre arranques.
    private let poolTab: ChosenPoolTab

    init() {
        let arguments: LaunchArguments
        do {
            arguments = try LaunchArguments(CommandLine.arguments.dropFirst())
        } catch {
            Self.refuse("CPA Quotas: \(error.message)", exitCode: Self.usageExitCode)
        }
        // A verificação do contrato nunca abre a interface: imprime e sai aqui.
        if arguments.verifyContract {
            // A verificação é dos pools reais, com as chaves do Keychain: não
            // se mistura com os dados fictícios nem com o ensaio.
            if arguments.fixture != nil {
                Self.refuse(
                    "CPA Quotas: --verify-contract and --fixture cannot be used together",
                    exitCode: Self.usageExitCode)
            }
            if arguments.rehearsal != nil {
                Self.refuse(
                    "CPA Quotas: --verify-contract and --rehearsal cannot be used together",
                    exitCode: Self.usageExitCode)
            }
            VerifyContractMode.run()
        }
        // A retirada dos avisos da desinstalação também não abre a interface:
        // retira e sai aqui. Os argumentos já recusaram qualquer outro modo com ela.
        if arguments.withdrawNotifications {
            UninstallMode.run()
        }

        // A pasta da app, a da memória dos avisos e as marcas. No ensaio a pasta
        // do ensaio faz de pasta da app: a de `~/Library` não se lê nem se escreve.
        let mode: LaunchMode
        do {
            mode = try LaunchMode(
                arguments, home: FileManager.default.homeDirectoryForCurrentUser,
                currentFolder: URL(filePath: FileManager.default.currentDirectoryPath, directoryHint: .isDirectory))
        } catch {
            // Uma pasta do ensaio na pasta da app, ou que o disco não deixa ler,
            // recusa-se antes de criar seja o que for: nada se lê nem se escreve
            // no que a app guardou.
            Self.refuse("CPA Quotas: \(error.message)", exitCode: Self.usageExitCode)
        }

        // Os adaptadores reais só se criam aqui.
        let clock = SystemStoreClock()
        let readerLog = ReaderLog()
        var liveReader: ManagementReader?
        if let fixture = arguments.fixture {
            store = FixtureMode.makeStore(file: fixture, clock: clock)
        } else if arguments.rehearsal != nil {
            // O ensaio: o mesmo leitor para a loja e para as ações, sobre o
            // servidor de gestão falso e as chaves fictícias da pasta do ensaio.
            let reader = RehearsalMode.makeReader(folder: mode.appFolder, log: readerLog)
            liveReader = reader
            store = StateStore(reader: reader, clock: clock)
        } else {
            // Um só leitor, para a loja e para as ações: é nele que vive o que
            // cada pool disse da chave. The adapters also set the active pools; the
            // sample data and the rehearsal keep the example ones.
            let adapters = LiveAdapters(log: readerLog)
            let reader = ManagementReader(transport: adapters.transport, keychain: adapters.keychain)
            liveReader = reader
            store = StateStore(reader: reader, clock: clock)
        }
        isSampleData = mode.showsSampleMarks
        // Nas preferências da app, fora da pasta da app. Com dados fictícios e no
        // ensaio fica só em memória: aí a app não escreve no que guardou.
        poolTab = ChosenPoolTab(defaults: mode.showsSampleMarks ? nil : .standard)
        let viewClock = ViewClock(clock: clock)
        self.viewClock = viewClock
        commands = Self.makeCommands(store: store, isSampleData: isSampleData, clock: viewClock)

        // Os avisos seguem a loja desde a primeira consulta. O adaptador das
        // notificações fica já como delegado, antes de o arranque acabar.
        notifications = NotificationsWiring(
            following: store, isSampleData: isSampleData, memoryFolder: mode.memoryFolder)

        // As ações escrevem pelo leitor da loja e leem pela mesma loja. Quem abre
        // o browser e quem escuta o retorno da reautenticação só existem quando
        // as ações correm: na app que lê os pools reais e no ensaio.
        let reauth = liveReader == nil ? nil : ReauthWiring()
        actions = ActionsWiring(
            store: store, reader: liveReader, actionsRun: mode.actionsRun, folder: mode.appFolder, clock: clock,
            listener: reauth?.listener, slots: reauth?.slots ?? ActionSlots())

        if let store {
            store.onCadenceFire = { delay in readerLog.cadenceFired(delay: delay) }
            Self.forwardSleepSignals(to: store)
            store.start()
        }
    }

    var body: some Scene {
        MenuBarHost(
            store: store, isSampleData: isSampleData, clock: viewClock, commands: commands,
            accountActions: actions.accountActions, poolTab: poolTab)
            // O rodapé lê daqui se os avisos estão desligados.
            .environment(notifications.status)
    }

    /// Os comandos do menu de comandos, com os adaptadores reais: a área de
    /// transferência, quem abre o relatório e quem fecha a app. Nenhum altera o CPA.
    private static func makeCommands(store: StateStore?, isSampleData: Bool, clock: ViewClock) -> QueryCommands {
        let reportOpener = ReportOpener(
            home: FileManager.default.homeDirectoryForCurrentUser, resources: Bundle.main.resourceURL)
        return QueryCommands(
            // O resumo copia o que o painel mostra, à hora a que se mostra.
            summary: { region in
                (store?.state ?? RefreshState()).summary(at: clock.now, in: region, isSampleData: isSampleData)
            },
            copy: { text in
                NSPasteboard.general.clearContents()
                NSPasteboard.general.setString(text, forType: .string)
            },
            // Com dados fictícios e no ensaio o relatório não abre: lia os pools reais.
            report: { ReportCommand(commandInstalled: reportOpener.canOpen, isSampleData: isSampleData) },
            openReport: {
                guard ReportCommand(commandInstalled: reportOpener.canOpen, isSampleData: isSampleData).canOpen
                else { return }
                reportOpener.open()
            },
            quit: { NSApplication.shared.terminate(nil) }
        )
    }

    /// Os sinais de o Mac suspender e de acordar chegam à loja: a cadência para
    /// com a suspensão e retoma, com uma consulta, ao acordar.
    private static func forwardSleepSignals(to store: StateStore) {
        let center = NSWorkspace.shared.notificationCenter
        center.addObserver(forName: NSWorkspace.willSleepNotification, object: nil, queue: .main) { _ in
            MainActor.assumeIsolated { store.macWillSleep() }
        }
        center.addObserver(forName: NSWorkspace.didWakeNotification, object: nil, queue: .main) { _ in
            MainActor.assumeIsolated { store.macDidWake() }
        }
    }

    private static func refuse(_ message: String, exitCode: Int32) -> Never {
        FileHandle.standardError.write(Data("\(message)\n".utf8))
        exit(exitCode)
    }
}
