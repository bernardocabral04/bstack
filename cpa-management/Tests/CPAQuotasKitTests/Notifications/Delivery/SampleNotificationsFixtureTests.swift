import Foundation
import Testing

@testable import CPAQuotasKit

// As fixtures de `Fixtures/sample-notifications/`, lidas como a app as lê com
// `--fixture`: pelo transporte dos dados fictícios, o leitor, a loja e o
// despacho dos avisos, com a entrega falsa. Cada teste arranca sobre
// `start.json` e troca o conteúdo do ficheiro, como o utilizador faz com a app a
// correr, e confere o aviso que sai.

/// A app com dados fictícios, sem interface, com os avisos ligados à loja.
@MainActor
private final class SampleNotificationsApp {
    let clock: FakeClock
    let store: StateStore
    let delivery: FakeNotificationDelivery
    private let dispatcher: NotificationDispatcher
    private let file: URL

    /// Arranca sobre `start.json` e faz a primeira consulta: o ponto de partida.
    /// - Parameter firstRefresh: a hora da primeira consulta. As seguintes vêm
    ///   de 2 em 2 minutos.
    init(firstRefresh: Date, delivery: FakeNotificationDelivery = FakeNotificationDelivery()) async throws {
        file = FileManager.default.temporaryDirectory
            .appendingPathComponent("sample-notifications-\(UUID().uuidString).json")
        clock = FakeClock(now: firstRefresh)
        self.delivery = delivery
        let transport = FixtureTransport(file: file, now: { [clock] in clock.now })
        store = StateStore(
            reader: ManagementReader(transport: transport, keychain: FixtureKeychain(file: file)), clock: clock)
        dispatcher = NotificationDispatcher(
            delivery: delivery, memoryFile: nil, marking: .sampleData, region: { panelRegion })
        dispatcher.launch()
        dispatcher.follow(store)
        // O arranque acaba quando a app fica a saber da autorização: daí em
        // diante só uma consulta volta a perguntar por ela.
        await eventually("o arranque acabar") { [dispatcher] in dispatcher.authorization != nil }
        try swap(to: "start")
        await refresh(advancing: false)
    }

    deinit { try? FileManager.default.removeItem(at: file) }

    /// Troca o conteúdo do ficheiro pelo de outra fixture.
    func swap(to fixture: String) throws {
        let source = try #require(
            Bundle.module.url(forResource: fixture, withExtension: "json", subdirectory: "Fixtures/sample-notifications"),
            "Falta a fixture \(fixture).json")
        try Data(contentsOf: source).write(to: file)
    }

    /// A consulta seguinte da cadência, 2 minutos depois, até os avisos dela saírem.
    func refresh(advancing: Bool = true) async {
        if advancing { clock.advance(by: 120) }
        // O despacho trata a consulta noutra tarefa: a última coisa que faz é
        // perguntar pela autorização.
        let asked = delivery.calls.count { $0 == .authorization }
        await store.refreshForAction()
        await eventually("o despacho tratar a consulta") { delivery.calls.count { $0 == .authorization } > asked }
    }

    var notifications: [AppNotification] { delivery.delivered }
}

private func at(_ clock: String) -> Date { instant("2026-12-16T\(clock):00Z") }

@MainActor
@Suite("As fixtures dos avisos com dados fictícios")
struct SampleNotificationsFixtureTests {
    @Test("start: o que o ficheiro mostra ao arrancar nunca avisa, e todas as contas se leem")
    func start() async throws {
        let app = try await SampleNotificationsApp(firstRefresh: at("17:56"))
        await app.refresh()
        await app.refresh()

        #expect(app.notifications == [])
        #expect(app.store.state.pools.values.map(\.status) == [.read, .read, .read])
        #expect(app.store.state.pools.values.compactMap(\.lastReading).map(\.accounts.count).sorted() == [2, 3, 4])
        #expect(app.store.state.sharedAccounts.map(\.pools) == [[.personal, .work, .studio]])
    }

    @Test("quota-20: «18% left in 7d», com a conta, o pool e a reposição, o subtítulo «Sample data» e sem som")
    func quotaAttention() async throws {
        let app = try await SampleNotificationsApp(firstRefresh: at("17:56"))

        try app.swap(to: "quota-20")
        await app.refresh()

        let notification = try #require(app.notifications.first)
        #expect(app.notifications.count == 1)
        #expect(notification.title == "18% left in 7d")
        #expect(notification.body == "Claude · w…@example.com in Work · resets Fri 07:45")
        #expect(notification.subtitle == "Sample data")
        #expect(notification.playsDefaultSound == false)
        #expect(notification.identifier.hasPrefix("sample-data-"))
    }

    @Test("quota-5 depois de quota-20: «4% left in 7d» substitui o aviso de 20%, com som")
    func quotaCritical() async throws {
        let app = try await SampleNotificationsApp(firstRefresh: at("17:54"))
        try app.swap(to: "quota-20")
        await app.refresh()
        let attention = try #require(app.notifications.first)

        try app.swap(to: "quota-5")
        await app.refresh()

        let notification = try #require(app.notifications.first)
        #expect(app.notifications.count == 1)
        #expect(notification.title == "4% left in 7d")
        #expect(notification.body == "Claude · w…@example.com in Work · resets Fri 07:45")
        #expect(notification.subtitle == "Sample data")
        #expect(notification.playsDefaultSound)
        #expect(notification.identifier == attention.identifier)
    }

    @Test("shared-quota: um só aviso pela conta partilhada, que nomeia os três pools")
    func sharedQuota() async throws {
        let app = try await SampleNotificationsApp(firstRefresh: at("17:56"))

        try app.swap(to: "shared-quota")
        await app.refresh()
        await app.refresh()

        #expect(app.notifications.map(\.title) == ["18% left in 7d"])
        #expect(app.notifications.map(\.body) == ["Codex · c…@example.com in Personal, Work, Studio · resets Tue 08:15"])
        #expect(app.notifications.map(\.playsDefaultSound) == [false])
    }

    @Test("reauthentication: à segunda consulta, «Token expired» e «Needs reauthentication», com som")
    func reauthentication() async throws {
        let app = try await SampleNotificationsApp(firstRefresh: at("17:54"))

        try app.swap(to: "reauthentication")
        await app.refresh()
        #expect(app.notifications == [])
        await app.refresh()

        #expect(app.notifications.map(\.title) == ["Token expired", "Needs reauthentication"])
        #expect(app.notifications.map(\.body) == ["Codex · r…@example.org in Work", "Codex · t…@example.org in Studio"])
        #expect(app.notifications.map(\.playsDefaultSound) == [true, true])
        #expect(app.notifications.map(\.subtitle) == ["Sample data", "Sample data"])
    }

    @Test("model-pause: à segunda consulta, «Paused for claude-opus until 19:30», sem som")
    func modelPause() async throws {
        let app = try await SampleNotificationsApp(firstRefresh: at("17:54"))

        try app.swap(to: "model-pause")
        await app.refresh()
        #expect(app.notifications == [])
        await app.refresh()

        #expect(app.notifications.map(\.title) == ["Paused for claude-opus until 19:30"])
        #expect(app.notifications.map(\.body) == ["Claude · m…@example.org in Personal"])
        #expect(app.notifications.map(\.playsDefaultSound) == [false])
    }

    @Test("unreachable: à segunda consulta, «Work unreachable» e «No response since 17:56», com som")
    func unreachable() async throws {
        let app = try await SampleNotificationsApp(firstRefresh: at("17:54"))

        try app.swap(to: "unreachable")
        await app.refresh()
        #expect(app.notifications == [])
        await app.refresh()

        #expect(app.notifications.map(\.title) == ["Work unreachable"])
        #expect(app.notifications.map(\.body) == ["No response since 17:56"])
        #expect(app.notifications.map(\.playsDefaultSound) == [true])
    }

    @Test("De volta a start, cada aviso sai do Notification Center, menos o de quota, que fica até 24 horas depois da reposição")
    func backToStart() async throws {
        let app = try await SampleNotificationsApp(firstRefresh: at("17:50"))
        for fixture in ["reauthentication", "model-pause", "unreachable"] {
            try app.swap(to: fixture)
            await app.refresh()
            await app.refresh()
            #expect(app.notifications.isEmpty == false, "\(fixture) não deu aviso")

            try app.swap(to: "start")
            await app.refresh()
            #expect(app.notifications == [], "o aviso de \(fixture) ficou")
        }

        try app.swap(to: "quota-20")
        await app.refresh()
        try app.swap(to: "start")
        await app.refresh()
        #expect(app.notifications.map(\.title) == ["18% left in 7d"])
    }

    @Test("Um arranque novo retira os avisos fictícios que o anterior deixou, e o que o ficheiro já mostra não volta a avisar")
    func nextLaunch() async throws {
        let first = try await SampleNotificationsApp(firstRefresh: at("17:54"))
        try first.swap(to: "reauthentication")
        await first.refresh()
        await first.refresh()
        #expect(first.notifications.count == 2)

        let second = try await SampleNotificationsApp(firstRefresh: at("18:10"), delivery: first.delivery)
        #expect(second.notifications == [])
        try second.swap(to: "reauthentication")
        await second.refresh()
        await second.refresh()
        #expect(second.notifications.count == 2)
    }

    @Test("A app pede a autorização com dados fictícios como em qualquer arranque")
    func asksAuthorization() async throws {
        let delivery = FakeNotificationDelivery(authorization: .notDetermined)

        _ = try await SampleNotificationsApp(firstRefresh: at("17:56"), delivery: delivery)

        #expect(delivery.requestCount == 1)
    }
}
