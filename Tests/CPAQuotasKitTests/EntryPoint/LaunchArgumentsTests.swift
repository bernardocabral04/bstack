import CPAQuotasKit
import Testing

@testable import CPAQuotas

@Suite("Ponto de entrada: os argumentos de arranque")
struct LaunchArgumentsTests {
    @Test("sem argumentos, como o LaunchAgent a arranca, nenhum modo fica ligado")
    func noArgumentsMeansNoMode() throws {
        let arguments = try LaunchArguments([])
        #expect(arguments.verifyContract == false)
        #expect(arguments.fixture == nil)
        #expect(arguments.rehearsal == nil)
        #expect(arguments.withdrawNotifications == false)
    }

    @Test("lê cada um dos quatro argumentos, com o seu valor")
    func readsEachArgument() throws {
        #expect(try LaunchArguments(["--verify-contract"]).verifyContract)
        #expect(try LaunchArguments(["--withdraw-notifications"]).withdrawNotifications)
        #expect(try LaunchArguments(["--fixture", "sample.json"]).fixture == "sample.json")
        #expect(try LaunchArguments(["--rehearsal", "local/rehearsal"]).rehearsal == "local/rehearsal")
    }

    @Test(
        "com --rehearsal e --fixture juntos, recusa arrancar, em qualquer ordem",
        arguments: [
            ["--rehearsal", "local/rehearsal", "--fixture", "sample.json"],
            ["--fixture", "sample.json", "--rehearsal", "local/rehearsal"],
        ]
    )
    func refusesRehearsalWithFixture(arguments: [String]) {
        #expect(throws: LaunchArgumentsError.rehearsalWithFixture) {
            try LaunchArguments(arguments)
        }
    }

    @Test(
        "a retirada dos avisos da desinstalação não se junta a nenhum outro modo, em qualquer ordem",
        arguments: [
            (["--withdraw-notifications", "--fixture", "sample.json"], "--fixture"),
            (["--rehearsal", "local/rehearsal", "--withdraw-notifications"], "--rehearsal"),
            (["--withdraw-notifications", "--verify-contract"], "--verify-contract"),
        ]
    )
    func refusesWithdrawingNotificationsWithAnotherMode(arguments: [String], other: String) {
        #expect(throws: LaunchArgumentsError.withdrawNotificationsWith(argument: other)) {
            try LaunchArguments(arguments)
        }
    }

    @Test("recusa um argumento sem o seu valor")
    func refusesAMissingValue() {
        #expect(throws: LaunchArgumentsError.missingValue(argument: "--fixture", value: "file")) {
            try LaunchArguments(["--fixture"])
        }
        #expect(throws: LaunchArgumentsError.missingValue(argument: "--rehearsal", value: "folder")) {
            try LaunchArguments(["--rehearsal", "--verify-contract"])
        }
        #expect(throws: LaunchArgumentsError.missingValue(argument: "--fixture", value: "file")) {
            try LaunchArguments(["--fixture", "-NSShowAllViews", "YES"])
        }
    }

    @Test(
        "recusa o que não conhece: um nome mal escrito não arranca a app contra os pools reais",
        arguments: ["--fixtrue", "-fixture", "—fixture", "sample.json"]
    )
    func refusesUnknownArguments(argument: String) {
        #expect(throws: LaunchArgumentsError.unknown(argument: argument)) {
            try LaunchArguments([argument])
        }
    }

    @Test("deixa passar, com o seu valor, o que o macOS aceita de qualquer app")
    func letsSystemArgumentsThrough() throws {
        let arguments = try LaunchArguments([
            "-NSDocumentRevisionsDebugMode", "YES", "-AppleLanguages", "(pt)", "--fixture", "sample.json",
        ])
        #expect(arguments.fixture == "sample.json")
        #expect(arguments.rehearsal == nil)
    }

    @Test("um argumento do macOS sem valor não engole o modo que vem a seguir")
    func aSystemArgumentNeverSwallowsAMode() throws {
        #expect(try LaunchArguments(["-NSQuitAlwaysKeepsWindows", "--verify-contract"]).verifyContract)
        #expect(try LaunchArguments(["-AppleLanguages", "--fixture", "sample.json"]).fixture == "sample.json")
        #expect(
            try LaunchArguments(["-NSShowAllViews", "-AppleLanguages", "(pt)", "--rehearsal", "local/rehearsal"])
                .rehearsal == "local/rehearsal")
        #expect(throws: LaunchArgumentsError.rehearsalWithFixture) {
            try LaunchArguments(["--fixture", "sample.json", "-NSShowAllViews", "--rehearsal", "local/rehearsal"])
        }
        #expect(throws: LaunchArgumentsError.unknown(argument: "--fixtrue")) {
            try LaunchArguments(["-NSShowAllViews", "--fixtrue", "sample.json"])
        }
    }
}

/// A entrega falsa da retirada: o Notification Center com os avisos da app. O
/// macOS retira-os sem pressa, e um aviso teimoso nunca sai.
private actor NotificationCenterFake: NotificationDelivery {
    private(set) var delivered: [String]
    private(set) var withdrawals: [[String]] = []
    /// Quantas leituras depois da retirada os avisos ainda aparecem.
    private let lag: Int
    private let stubborn: Set<String>
    private var readsSinceWithdrawal = 0
    private var pending: Set<String> = []

    init(delivered: [String], lag: Int = 0, stubborn: Set<String> = []) {
        self.delivered = delivered
        self.lag = lag
        self.stubborn = stubborn
    }

    func authorization() async -> NotificationAuthorization { .authorized }
    func requestAuthorization() async -> Bool { true }
    func deliver(_ notification: AppNotification) async throws { delivered.append(notification.identifier) }

    func withdraw(identifiers: [String]) async {
        withdrawals.append(identifiers)
        pending.formUnion(Set(identifiers).subtracting(stubborn))
        readsSinceWithdrawal = 0
    }

    func deliveredIdentifiers() async -> [String] {
        if readsSinceWithdrawal >= lag {
            delivered.removeAll(where: pending.contains)
            pending = []
        }
        readsSinceWithdrawal += 1
        return delivered
    }
}

@Suite("Ponto de entrada: a retirada dos avisos na desinstalação")
struct UninstallModeTests {
    @Test("retira do Notification Center todos os avisos da app, os de dados fictícios incluídos")
    func withdrawsEveryNotificationOfTheApp() async {
        let center = NotificationCenterFake(delivered: ["3f2a", "sample-data-77c1", "9b0e"])

        let withdrawn = await UninstallMode.withdrawAll(from: center, pause: {})

        #expect(withdrawn)
        #expect(await center.delivered.isEmpty)
        #expect(await center.withdrawals == [["3f2a", "sample-data-77c1", "9b0e"]])
    }

    @Test("sem avisos no Notification Center não há nada a retirar, e não é erro")
    func nothingDeliveredIsNotAnError() async {
        let center = NotificationCenterFake(delivered: [])

        #expect(await UninstallMode.withdrawAll(from: center, pause: {}))
        #expect(await center.withdrawals.isEmpty)
    }

    @Test("espera que o macOS os retire, que não o faz logo")
    func waitsForMacOSToWithdrawThem() async {
        let center = NotificationCenterFake(delivered: ["3f2a"], lag: 3)

        let withdrawn = await UninstallMode.withdrawAll(from: center, pause: {})

        #expect(withdrawn)
        #expect(await center.delivered.isEmpty)
    }

    @Test("um aviso que fica no Notification Center diz-se: a desinstalação avisa que ficou")
    func aNotificationThatStaysIsReported() async {
        let center = NotificationCenterFake(delivered: ["3f2a", "9b0e"], stubborn: ["9b0e"])

        let withdrawn = await UninstallMode.withdrawAll(from: center, pause: {})

        #expect(!withdrawn)
        #expect(await center.delivered == ["9b0e"])
    }
}
