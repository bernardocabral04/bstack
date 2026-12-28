import Foundation
import Synchronization
import Testing

@testable import CPAQuotasKit

// O despacho dos avisos, com a entrega falsa e a memória numa pasta falsa: a
// cada consulta correm as regras, a memória grava-se e só depois se retira e
// se envia. Nenhum teste envia uma notificação verdadeira.

/// A app dos avisos, sem interface: o despacho sobre a entrega falsa. Um
/// «reinício» é uma app nova com a mesma pasta e a mesma entrega.
@MainActor
final class NotificationsApp {
    let dispatcher: NotificationDispatcher
    var now: Date

    /// - Parameter folder: a pasta da app. `nil` com dados fictícios, em que a
    ///   memória fica só em memória.
    init(delivery: FakeNotificationDelivery, folder: URL?, marking: NotificationMarking = .real, now: Date = queryNow) {
        dispatcher = NotificationDispatcher(
            delivery: delivery, memoryFile: folder.map(SituationMemoryFile.init), marking: marking,
            region: { panelRegion })
        self.now = now
    }

    /// Uma consulta acabou: o despacho trata dela, e a hora avança 2 minutos.
    func refresh(_ refresh: Refresh, unreachableSince: [Pool: Date] = [:]) async {
        await dispatcher.handle(refresh, at: now, unreachableSince: unreachableSince)
        now = now.addingTimeInterval(2 * minute)
    }
}

private let expired = account("r…@example.org", provider: .codex, state: .tokenExpired)
private let renewed = account("r…@example.org", provider: .codex)

@MainActor
@Suite("O despacho dos avisos a cada consulta")
struct NotificationDispatcherTests {
    let delivery = FakeNotificationDelivery()

    @Test("Uma situação nova sai como um aviso, com o identificador da situação, o texto e o som")
    func sends() async throws {
        try await withFakeAppFolder { folder in
            let app = NotificationsApp(delivery: delivery, folder: folder)
            await app.refresh(workConsulted(quotaAccount(40, at: app.now, address: "w…@example.com")))
            #expect(delivery.delivered == [])

            let low = quotaAccount(4, at: app.now, address: "w…@example.com")
            await app.refresh(workConsulted(low))

            let window = try #require(low.windows.first)
            #expect(
                delivery.delivered == [
                    AppNotification(
                        identifier: SituationHash.quota(
                            pool: .work, provider: .claude, credentialName: low.credentialName, window: window
                        ).hex,
                        title: "4% left in 7d",
                        body: "Claude · w…@example.com in Work · resets Sat 12:00",
                        subtitle: nil,
                        playsDefaultSound: true)
                ])
        }
    }

    @Test("As situações que se confirmam avisam à segunda consulta seguida, uma vez")
    func confirmed() async throws {
        try await withFakeAppFolder { folder in
            let app = NotificationsApp(delivery: delivery, folder: folder)
            await app.refresh(workConsulted(renewed))

            await app.refresh(workConsulted(expired))
            #expect(delivery.delivered == [])
            await app.refresh(workConsulted(expired))
            await app.refresh(workConsulted(expired))

            #expect(delivery.delivered.map(\.title) == ["Token expired"])
            #expect(delivery.delivered.map(\.identifier) == [SituationHash.reauthentication(expired).hex])
            #expect(delivery.calls.count { if case .deliver = $0 { true } else { false } } == 1)
        }
    }

    @Test("Quando a situação acaba, o aviso sai do Notification Center")
    func withdraws() async throws {
        try await withFakeAppFolder { folder in
            let app = NotificationsApp(delivery: delivery, folder: folder)
            await app.refresh(workConsulted(renewed))
            await app.refresh(workConsulted(expired))
            await app.refresh(workConsulted(expired))
            #expect(delivery.delivered.count == 1)

            await app.refresh(workConsulted(renewed))

            #expect(delivery.delivered == [])
            #expect(delivery.calls.contains(.withdraw([SituationHash.reauthentication(expired).hex])))
        }
    }

    @Test("O pool que deixou de responder avisa com a hora que a loja guarda")
    func poolUnreachable() async throws {
        try await withFakeAppFolder { folder in
            let app = NotificationsApp(delivery: delivery, folder: folder, now: panelNow.addingTimeInterval(-4 * minute))
            await app.refresh(consulted())
            let since = app.now
            let workSilent = consulted([.work: .unreachable(.timedOut)])

            await app.refresh(workSilent, unreachableSince: [.work: since])
            await app.refresh(workSilent, unreachableSince: [.work: since])

            #expect(delivery.delivered.map(\.title) == ["Work unreachable"])
            #expect(delivery.delivered.map(\.body) == ["No response since 17:56"])
            #expect(delivery.delivered.map(\.playsDefaultSound) == [true])
        }
    }

    @Test("Uma consulta falhada não envia, não retira e não grava nada")
    func failedRefresh() async throws {
        try await withFakeAppFolder { folder in
            let app = NotificationsApp(delivery: delivery, folder: folder)

            await app.refresh(noPoolAnswered)

            #expect(delivery.calls.contains { if case .deliver = $0 { true } else { false } } == false)
            #expect(delivery.calls.contains { if case .withdraw = $0 { true } else { false } } == false)
            #expect(FileManager.default.fileExists(atPath: folder.path) == false)
        }
    }

    // MARK: A memória

    @Test("A memória grava-se antes de cada envio")
    func savesBeforeSending() async throws {
        try await withFakeAppFolder { folder in
            let app = NotificationsApp(delivery: delivery, folder: folder)
            await app.refresh(workConsulted(renewed))
            await app.refresh(workConsulted(expired))
            let hash = SituationHash.reauthentication(expired)
            #expect(SituationMemoryFile(folder: folder).load()?.entries[hash]?.mark == .seenOnce)

            // O que o disco tem no momento em que o aviso é entregue ao macOS.
            let onDisk = Mutex<SituationMemory.Mark?>(nil)
            delivery.onDeliver {
                let mark = SituationMemoryFile(folder: folder).load()?.entries[hash]?.mark
                onDisk.withLock { $0 = mark }
            }
            await app.refresh(workConsulted(expired))

            #expect(delivery.delivered.count == 1)
            #expect(onDisk.withLock { $0 } == .notified)
        }
    }

    @Test("Uma falha a meio do envio perde o aviso e nunca o repete, nem depois de reiniciar")
    func failureMidwayNeverRepeats() async throws {
        try await withFakeAppFolder { folder in
            let app = NotificationsApp(delivery: delivery, folder: folder)
            await app.refresh(workConsulted(renewed))
            await app.refresh(workConsulted(expired))
            // O envio falha: a app fecha a meio, ou o macOS recusa o aviso.
            delivery.set(.denied)
            await app.refresh(workConsulted(expired))
            delivery.set(.authorized)
            #expect(delivery.delivered == [])

            await app.refresh(workConsulted(expired))
            let restarted = NotificationsApp(delivery: delivery, folder: folder, now: app.now)
            await restarted.refresh(workConsulted(expired))

            #expect(delivery.delivered == [])
        }
    }

    @Test("Se a memória não se consegue gravar, nada se envia, e a consulta seguinte tenta outra vez")
    func cannotSave() async throws {
        try await withFakeAppFolder { folder in
            let app = NotificationsApp(delivery: delivery, folder: folder)
            await app.refresh(workConsulted(renewed))
            await app.refresh(workConsulted(expired))
            // No lugar do ficheiro da memória fica uma pasta: a gravação falha.
            let file = folder.appendingPathComponent(SituationMemoryFile.fileName)
            try FileManager.default.removeItem(at: file)
            try FileManager.default.createDirectory(at: file.appendingPathComponent("in-the-way"), withIntermediateDirectories: true)

            await app.refresh(workConsulted(expired))
            #expect(delivery.delivered == [])

            try FileManager.default.removeItem(at: file)
            await app.refresh(workConsulted(expired))
            #expect(delivery.delivered.map(\.title) == ["Token expired"])
        }
    }

    @Test("Reiniciar a app não repete avisos")
    func restartDoesNotRepeat() async throws {
        try await withFakeAppFolder { folder in
            let app = NotificationsApp(delivery: delivery, folder: folder)
            await app.refresh(workConsulted(quotaAccount(40, at: app.now), renewed))
            await app.refresh(workConsulted(quotaAccount(18, at: app.now), expired))
            await app.refresh(workConsulted(quotaAccount(18, at: app.now), expired))
            #expect(delivery.delivered.map(\.title) == ["18% left in 7d", "Token expired"])
            delivery.forgetCalls()

            let restarted = NotificationsApp(delivery: delivery, folder: folder, now: app.now)
            await restarted.dispatcher.start()
            await restarted.refresh(workConsulted(quotaAccount(18, at: restarted.now), expired))
            await restarted.refresh(workConsulted(quotaAccount(17, at: restarted.now), expired))

            #expect(delivery.calls.contains { if case .deliver = $0 { true } else { false } } == false)
            #expect(delivery.delivered.map(\.title) == ["18% left in 7d", "Token expired"])
        }
    }

    @Test("O que surgiu com a app fechada avisa ao arrancar")
    func notifiesAtLaunchOfWhatAppearedWhileClosed() async throws {
        try await withFakeAppFolder { folder in
            let app = NotificationsApp(delivery: delivery, folder: folder)
            await app.refresh(workConsulted(quotaAccount(40, at: app.now)))
            #expect(delivery.delivered == [])

            let restarted = NotificationsApp(delivery: delivery, folder: folder, now: app.now.addingTimeInterval(3 * hour))
            await restarted.dispatcher.start()
            await restarted.refresh(workConsulted(quotaAccount(18, at: restarted.now)))

            #expect(delivery.delivered.map(\.title) == ["18% left in 7d"])
        }
    }

    @Test("Uma situação que acabou com a app fechada perde o aviso depois de reiniciar")
    func withdrawsAfterRestart() async throws {
        try await withFakeAppFolder { folder in
            let app = NotificationsApp(delivery: delivery, folder: folder)
            await app.refresh(workConsulted(renewed))
            await app.refresh(workConsulted(expired))
            await app.refresh(workConsulted(expired))
            #expect(delivery.delivered.map(\.title) == ["Token expired"])

            let restarted = NotificationsApp(delivery: delivery, folder: folder, now: app.now.addingTimeInterval(3 * hour))
            await restarted.dispatcher.start()
            #expect(delivery.delivered.map(\.title) == ["Token expired"])
            await restarted.refresh(workConsulted(renewed))

            #expect(delivery.delivered == [])
        }
    }

    @Test("Sem memória, o que está em curso na primeira consulta fica como já avisado, e uma descida nova ainda avisa")
    func startingPoint() async throws {
        try await withFakeAppFolder { folder in
            let app = NotificationsApp(delivery: delivery, folder: folder)

            await app.refresh(workConsulted(quotaAccount(18, at: app.now), expired))
            await app.refresh(workConsulted(quotaAccount(18, at: app.now), expired))
            #expect(delivery.delivered == [])
            #expect(SituationMemoryFile(folder: folder).load() != nil)

            await app.refresh(workConsulted(quotaAccount(4, at: app.now), expired))
            #expect(delivery.delivered.map(\.title) == ["4% left in 7d"])
        }
    }

    @Test("Um ficheiro de memória ilegível trata-se como falta de memória")
    func unreadableMemory() async throws {
        try await withFakeAppFolder { folder in
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            try Data("{ not a memory".utf8).write(to: folder.appendingPathComponent(SituationMemoryFile.fileName))
            let app = NotificationsApp(delivery: delivery, folder: folder)

            await app.refresh(workConsulted(quotaAccount(18, at: app.now)))

            #expect(delivery.delivered == [])
            #expect(SituationMemoryFile(folder: folder).load()?.entries.count == 1)
        }
    }

    @Test("Com a memória perdida, o ponto de partida retira os avisos de situações que já acabaram e deixa os das que continuam")
    func lostMemoryWithdrawsOrphans() async throws {
        try await withFakeAppFolder { folder in
            let other = account("d…@example.org", provider: .codex, state: .needsReauthentication)
            let app = NotificationsApp(delivery: delivery, folder: folder)
            await app.refresh(workConsulted(renewed))
            await app.refresh(workConsulted(expired, other))
            await app.refresh(workConsulted(expired, other))
            #expect(delivery.delivered.map(\.title) == ["Token expired", "Needs reauthentication"])
            try FileManager.default.removeItem(at: folder.appendingPathComponent(SituationMemoryFile.fileName))

            // Uma das contas foi reautenticada com a app fechada e sem memória.
            let restarted = NotificationsApp(delivery: delivery, folder: folder, now: app.now)
            await restarted.dispatcher.start()
            #expect(delivery.delivered.count == 2)
            await restarted.refresh(workConsulted(renewed, other))

            #expect(delivery.delivered.map(\.title) == ["Needs reauthentication"])

            // O que ficou continua a sair quando a sua situação acaba.
            await restarted.refresh(workConsulted(renewed))
            #expect(delivery.delivered == [])
        }
    }

    @Test("Com a memória perdida, o aviso de um pool que o ponto de partida não leu por inteiro fica")
    func lostMemoryLeavesUnreadPools() async throws {
        try await withFakeAppFolder { folder in
            let app = NotificationsApp(delivery: delivery, folder: folder)
            await app.refresh(workConsulted(renewed))
            await app.refresh(workConsulted(expired))
            await app.refresh(workConsulted(expired))
            #expect(delivery.delivered.map(\.title) == ["Token expired"])
            try FileManager.default.removeItem(at: folder.appendingPathComponent(SituationMemoryFile.fileName))

            // Ao arrancar sem memória, o Work não responde, e depois responde em
            // parte: não se sabe se a situação da conta acabou.
            let restarted = NotificationsApp(delivery: delivery, folder: folder, now: app.now)
            await restarted.refresh(consulted([.work: .unreachable(.timedOut)]))
            #expect(delivery.delivered.map(\.title) == ["Token expired"])

            try FileManager.default.removeItem(at: folder.appendingPathComponent(SituationMemoryFile.fileName))
            let again = NotificationsApp(delivery: delivery, folder: folder, now: restarted.now)
            await again.refresh(consulted([.work: .partial(listing(.work, unreadable: 1))]))
            #expect(delivery.delivered.map(\.title) == ["Token expired"])
        }
    }

    @Test("Com a memória perdida, os avisos de dados fictícios que estiverem no Notification Center ficam")
    func lostMemoryLeavesSampleNotifications() async throws {
        try await withFakeAppFolder { folder in
            let sample = NotificationsApp(delivery: delivery, folder: nil, marking: .sampleData)
            await sample.refresh(workConsulted(renewed))
            await sample.refresh(workConsulted(expired))
            await sample.refresh(workConsulted(expired))

            let app = NotificationsApp(delivery: delivery, folder: folder)
            await app.refresh(workConsulted(renewed))

            #expect(delivery.delivered.map(\.subtitle) == ["Sample data"])
        }
    }

    @Test("Um aviso verdadeiro não leva subtítulo")
    func realNotificationHasNoSubtitle() async throws {
        try await withFakeAppFolder { folder in
            let app = NotificationsApp(delivery: delivery, folder: folder)
            await app.refresh(workConsulted(quotaAccount(40, at: app.now)))
            await app.refresh(workConsulted(quotaAccount(18, at: app.now)))

            #expect(delivery.delivered.map(\.subtitle) == [nil])
        }
    }
}

@MainActor
@Suite("A autorização dos avisos")
struct NotificationAuthorizationTests {
    @Test("No primeiro arranque a app pede a autorização, uma vez")
    func asksAtFirstLaunch() async throws {
        try await withFakeAppFolder { folder in
            let delivery = FakeNotificationDelivery(authorization: .notDetermined, answer: true)
            let app = NotificationsApp(delivery: delivery, folder: folder)

            await app.dispatcher.start()

            #expect(delivery.requestCount == 1)
            #expect(app.dispatcher.authorization == .authorized)
        }
    }

    @Test("Com a autorização já recusada a app nunca insiste: nem ao arrancar, nem a cada consulta")
    func neverInsists() async throws {
        try await withFakeAppFolder { folder in
            let delivery = FakeNotificationDelivery(authorization: .notDetermined, answer: false)
            let first = NotificationsApp(delivery: delivery, folder: folder)
            await first.dispatcher.start()
            #expect(first.dispatcher.authorization == .denied)

            let app = NotificationsApp(delivery: delivery, folder: folder)
            await app.dispatcher.start()
            await app.refresh(workConsulted(quotaAccount(40, at: app.now)))
            await app.refresh(workConsulted(quotaAccount(18, at: app.now)))

            #expect(delivery.requestCount == 1)
            #expect(app.dispatcher.authorization == .denied)
        }
    }

    @Test("Com a autorização já dada a app não volta a pedir")
    func alreadyAuthorized() async throws {
        try await withFakeAppFolder { folder in
            let delivery = FakeNotificationDelivery(authorization: .authorized)
            let app = NotificationsApp(delivery: delivery, folder: folder)

            await app.dispatcher.start()

            #expect(delivery.requestCount == 0)
            #expect(app.dispatcher.authorization == .authorized)
        }
    }

    @Test("Com a autorização recusada, a memória avança como se os avisos fossem entregues: ligá-los depois não traz os antigos")
    func deniedAdvancesMemory() async throws {
        try await withFakeAppFolder { folder in
            let delivery = FakeNotificationDelivery(authorization: .denied)
            let app = NotificationsApp(delivery: delivery, folder: folder)
            await app.dispatcher.start()
            await app.refresh(workConsulted(quotaAccount(40, at: app.now)))

            await app.refresh(workConsulted(quotaAccount(18, at: app.now)))
            #expect(delivery.delivered == [])
            let quota = try #require(SituationMemoryFile(folder: folder).load()?.entries.values.first)
            #expect(quota.mark == .notifiedThreshold(.attention, holdsNotice: true))

            delivery.set(.authorized)
            await app.refresh(workConsulted(quotaAccount(18, at: app.now)))
            #expect(delivery.delivered == [])

            await app.refresh(workConsulted(quotaAccount(4, at: app.now)))
            #expect(delivery.delivered.map(\.title) == ["4% left in 7d"])
        }
    }

    @Test("A app dá pela autorização que muda nas Definições à consulta seguinte, e avisa quem a mostra")
    func followsSettings() async throws {
        try await withFakeAppFolder { folder in
            let delivery = FakeNotificationDelivery(authorization: .authorized)
            let app = NotificationsApp(delivery: delivery, folder: folder)
            var seen: [NotificationAuthorization] = []
            app.dispatcher.onAuthorizationChange = { seen.append($0) }
            await app.dispatcher.start()

            delivery.set(.denied)
            await app.refresh(consulted())
            await app.refresh(consulted())
            delivery.set(.authorized)
            await app.refresh(noPoolAnswered)

            #expect(seen == [.authorized, .denied, .authorized])
            #expect(delivery.requestCount == 0)
        }
    }
}

@MainActor
@Suite("Os avisos com dados fictícios")
struct SampleNotificationTests {
    let delivery = FakeNotificationDelivery()

    @Test("Um aviso de dados fictícios leva o subtítulo «Sample data» e um identificador que não é o do aviso verdadeiro")
    func marked() async throws {
        let app = NotificationsApp(delivery: delivery, folder: nil, marking: .sampleData)
        await app.refresh(workConsulted(renewed))
        await app.refresh(workConsulted(expired))
        await app.refresh(workConsulted(expired))

        let notification = try #require(delivery.delivered.first)
        let real = SituationHash.reauthentication(expired).hex
        #expect(notification.title == "Token expired")
        #expect(notification.subtitle == "Sample data")
        #expect(notification.identifier != real)
        #expect(notification.identifier == "sample-data-" + real)
    }

    @Test("O aviso de dados fictícios sai pelo seu identificador quando a situação acaba, e o verdadeiro fica")
    func withdrawsItsOwn() async throws {
        try await withFakeAppFolder { folder in
            let real = NotificationsApp(delivery: delivery, folder: folder)
            await real.refresh(workConsulted(renewed))
            await real.refresh(workConsulted(expired))
            await real.refresh(workConsulted(expired))
            let app = NotificationsApp(delivery: delivery, folder: nil, marking: .sampleData)
            await app.refresh(workConsulted(renewed))
            await app.refresh(workConsulted(expired))
            await app.refresh(workConsulted(expired))
            #expect(delivery.delivered.map(\.subtitle) == [nil, "Sample data"])

            await app.refresh(workConsulted(renewed))

            #expect(delivery.delivered.map(\.subtitle) == [nil])
        }
    }

    @Test("Cada arranque começa sem memória: retira os avisos fictícios do arranque anterior, deixa os verdadeiros e parte do ponto de partida")
    func eachLaunchStartsOver() async throws {
        try await withFakeAppFolder { folder in
            let real = NotificationsApp(delivery: delivery, folder: folder)
            await real.refresh(workConsulted(renewed))
            await real.refresh(workConsulted(expired))
            await real.refresh(workConsulted(expired))
            let first = NotificationsApp(delivery: delivery, folder: nil, marking: .sampleData)
            await first.dispatcher.start()
            await first.refresh(workConsulted(quotaAccount(40, at: first.now), renewed))
            await first.refresh(workConsulted(quotaAccount(18, at: first.now), expired))
            await first.refresh(workConsulted(quotaAccount(18, at: first.now), expired))
            #expect(delivery.delivered.map(\.subtitle) == [nil, "Sample data", "Sample data"])

            let second = NotificationsApp(delivery: delivery, folder: nil, marking: .sampleData, now: first.now)
            await second.dispatcher.start()
            #expect(delivery.delivered.map(\.subtitle) == [nil])

            // O que o ficheiro já mostra ao arrancar nunca avisa.
            await second.refresh(workConsulted(quotaAccount(18, at: second.now), expired))
            await second.refresh(workConsulted(quotaAccount(18, at: second.now), expired))
            #expect(delivery.delivered.map(\.subtitle) == [nil])

            await second.refresh(workConsulted(quotaAccount(4, at: second.now), expired))
            #expect(delivery.delivered.map(\.title) == ["Token expired", "4% left in 7d"])
        }
    }

    @Test("Um arranque verdadeiro não retira os avisos de dados fictícios, nem os seus")
    func realLaunchLeavesNotifications() async throws {
        try await withFakeAppFolder { folder in
            let sample = NotificationsApp(delivery: delivery, folder: nil, marking: .sampleData)
            await sample.refresh(workConsulted(renewed))
            await sample.refresh(workConsulted(expired))
            await sample.refresh(workConsulted(expired))
            let first = NotificationsApp(delivery: delivery, folder: folder)
            await first.refresh(workConsulted(renewed))
            await first.refresh(workConsulted(expired))
            await first.refresh(workConsulted(expired))

            let restarted = NotificationsApp(delivery: delivery, folder: folder, now: first.now)
            await restarted.dispatcher.start()

            #expect(delivery.delivered.map(\.subtitle) == ["Sample data", nil])
        }
    }

    @Test("A app pede a autorização com dados fictícios como em qualquer arranque")
    func asksAuthorization() async {
        let delivery = FakeNotificationDelivery(authorization: .notDetermined)
        let app = NotificationsApp(delivery: delivery, folder: nil, marking: .sampleData)

        await app.dispatcher.start()

        #expect(delivery.requestCount == 1)
    }
}
