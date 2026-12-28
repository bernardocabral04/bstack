import Foundation
import Testing

@testable import CPAQuotasKit

// Os textos e o som de cada aviso, como a tabela «Avisos da app» do ADR 0012 os
// escreve. A hora dada é quarta-feira, 16 de dezembro de 2026, 12:00 UTC.

private let fridayMorning = instant("2026-12-18T07:45:00Z")
private let tuesdayMorning = instant("2026-12-22T08:15:00Z")

private func sevenDays(_ remaining: Double, reset: Date) -> QuotaWindow {
    QuotaWindow(
        name: "7d", kind: .general, duration: 7 * day, reset: reset,
        reading: Reading(remainingPercent: remaining, observedAt: queryNow.addingTimeInterval(-minute)))
}

private func text(
    of kind: Situation.Kind, at now: Date = queryNow, unreachableSince: [Pool: Date] = [:]
) -> NotificationText {
    NotificationWording.text(
        of: Situation(id: SituationHash(hex: "00"), kind: kind), at: now, in: panelRegion,
        unreachableSince: unreachableSince)
}

@Suite("Os textos e o som dos avisos")
struct NotificationWordingTests {
    @Test("A quota a 20% diz o número e a janela no título, a conta, o pool e a reposição no corpo, sem som")
    func quotaAttention() {
        let window = sevenDays(18, reset: fridayMorning)
        let notification = text(of: .quotaThreshold(.attention, window: window, accounts: [account("w…@example.com", windows: [window])]))

        #expect(notification.title == "18% left in 7d")
        #expect(notification.body == "Claude · w…@example.com in Work · resets Fri 07:45")
        #expect(notification.playsDefaultSound == false)
    }

    @Test("A quota a 5% leva o mesmo corpo, sem palavra a mais no título, e toca o som")
    func quotaCritical() {
        let window = sevenDays(4, reset: fridayMorning)
        let notification = text(of: .quotaThreshold(.critical, window: window, accounts: [account("w…@example.com", windows: [window])]))

        #expect(notification.title == "4% left in 7d")
        #expect(notification.body == "Claude · w…@example.com in Work · resets Fri 07:45")
        #expect(notification.playsDefaultSound)
    }

    @Test("A quota de uma conta partilhada nomeia os pools no corpo, e o som é o do limiar")
    func sharedQuota() {
        let window = sevenDays(18, reset: tuesdayMorning)
        let accounts = Pool.allCases.map { account("c…@example.com", pool: $0, provider: .codex, windows: [window]) }

        let attention = text(of: .quotaThreshold(.attention, window: window, accounts: accounts))
        let critical = text(of: .quotaThreshold(.critical, window: sevenDays(3, reset: tuesdayMorning), accounts: accounts))

        #expect(attention.title == "18% left in 7d")
        #expect(attention.body == "Codex · c…@example.com in Personal, Work, Studio · resets Tue 08:15")
        #expect(attention.playsDefaultSound == false)
        #expect(critical.title == "3% left in 7d")
        #expect(critical.playsDefaultSound)
    }

    @Test("A janela escreve-se como no painel, e uma reposição de hoje só leva a hora")
    func windowNames() {
        let fiveHours = QuotaWindow(
            name: "5h", kind: .general, duration: 5 * hour, reset: queryNow.addingTimeInterval(6 * hour + 40 * minute),
            reading: Reading(remainingPercent: 0.4, observedAt: queryNow))
        let perModel = QuotaWindow(
            name: "7d_sonnet", kind: .perModel, duration: 7 * day, reset: fridayMorning,
            reading: Reading(remainingPercent: 20, observedAt: queryNow))

        let short = text(of: .quotaThreshold(.critical, window: fiveHours, accounts: [account(windows: [fiveHours])]))
        let model = text(of: .quotaThreshold(.attention, window: perModel, accounts: [account(windows: [perModel])]))

        #expect(short.title == "<1% left in 5h")
        #expect(short.body == "Claude · a…@example.com in Work · resets 18:40")
        #expect(model.title == "20% left in 7d · per model")
    }

    @Test("A conta a reautenticar diz o seu estado no título, a conta e o pool no corpo, e toca o som")
    func reauthentication() {
        let expired = text(of: .reauthentication(accounts: [account("r…@example.org", provider: .codex, state: .tokenExpired)]))
        let required = text(
            of: .reauthentication(accounts: [account("r…@example.org", provider: .codex, state: .needsReauthentication)]))

        #expect(expired.title == "Token expired")
        #expect(expired.body == "Codex · r…@example.org in Work")
        #expect(expired.playsDefaultSound)
        #expect(required.title == "Needs reauthentication")
        #expect(required.body == "Codex · r…@example.org in Work")
        #expect(required.playsDefaultSound)
    }

    @Test("A conta partilhada a reautenticar nomeia os pools")
    func sharedReauthentication() {
        let accounts = [Pool.personal, .work].map { account("r…@example.org", pool: $0, provider: .codex, state: .tokenExpired) }

        #expect(text(of: .reauthentication(accounts: accounts)).body == "Codex · r…@example.org in Personal, Work")
    }

    @Test("Numa conta partilhada com estados diferentes, o título diz o do primeiro pool que o aviso nomeia")
    func sharedReauthenticationWithTwoStates() {
        let accounts = [
            account("r…@example.org", pool: .personal, provider: .codex, state: .needsReauthentication),
            account("r…@example.org", pool: .work, provider: .codex, state: .tokenExpired),
        ]

        let notification = text(of: .reauthentication(accounts: accounts))

        #expect(notification.title == "Needs reauthentication")
        #expect(notification.body == "Codex · r…@example.org in Personal, Work")
    }

    @Test("A pausa por modelo diz o modelo e a hora de fim no título, a conta e o pool no corpo, sem som")
    func modelPause() {
        let pause = ModelPause(model: "claude-opus", until: instant("2026-12-16T19:30:00Z"), httpStatus: 429)
        let notification = text(of: .modelPause(pause, accounts: [account("m…@example.org", pool: .personal, pauses: [pause])]))

        #expect(notification.title == "Paused for claude-opus until 19:30")
        #expect(notification.body == "Claude · m…@example.org in Personal")
        #expect(notification.playsDefaultSound == false)
    }

    @Test("Uma pausa que acaba noutro dia leva o dia na hora de fim")
    func modelPauseAnotherDay() {
        let pause = ModelPause(model: "claude-opus", until: fridayMorning, httpStatus: nil)
        let notification = text(of: .modelPause(pause, accounts: [account("m…@example.org", pool: .personal, pauses: [pause])]))

        #expect(notification.title == "Paused for claude-opus until Fri 07:45")
    }

    @Test("O pool que deixou de responder diz-se no título, desde quando no corpo, e toca o som")
    func poolUnreachable() {
        let notification = text(
            of: .poolUnreachable(.work), at: panelNow, unreachableSince: [.work: panelNow.addingTimeInterval(-2 * minute)])

        #expect(notification.title == "Work unreachable")
        #expect(notification.body == "No response since 17:56")
        #expect(notification.playsDefaultSound)
    }

    @Test("Sem a hora da primeira consulta sem resposta, o corpo diz a hora do aviso")
    func poolUnreachableWithoutSince() {
        let notification = text(of: .poolUnreachable(.studio), at: panelNow)

        #expect(notification.title == "Studio unreachable")
        #expect(notification.body == "No response since 17:58")
    }
}
