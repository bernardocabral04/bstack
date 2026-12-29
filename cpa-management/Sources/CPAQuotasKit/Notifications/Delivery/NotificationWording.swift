import Foundation

/// O que um aviso diz: o título, o corpo e se toca o som.
struct NotificationText: Hashable, Sendable {
    let title: String
    let body: String
    let playsDefaultSound: Bool
}

/// Os textos e o som dos avisos da app, escritos como a tabela «Avisos da app»
/// do ADR 0012 os escreve: o título é o facto, com o número ou o estado à
/// cabeça, e o corpo diz a conta e o pool. O som só toca no que pede um gesto ou
/// trava pedidos: a quota a 5%, a conta a reautenticar e o pool que deixou de
/// responder.
enum NotificationWording {
    /// O subtítulo de um aviso de dados fictícios: as palavras do rodapé.
    static let sampleData = "Sample data"

    /// O texto do aviso de uma situação.
    /// - Parameters:
    ///   - now: a hora da consulta que deu o aviso. As horas de outro dia levam o dia.
    ///   - unreachableSince: a hora da primeira consulta a que cada pool deixou
    ///     de responder, que é a loja de estado que guarda.
    static func text(
        of situation: Situation, at now: Date, in region: RegionSettings, unreachableSince: [Pool: Date]
    ) -> NotificationText {
        switch situation.kind {
        case .quotaThreshold(let threshold, let window, let accounts):
            let reset = CompactNumber.dayAndClock(window.reset, at: now, in: region)
            return NotificationText(
                title: "\(CompactNumber.percent(window.reading.remainingPercent)) left in \(window.label)",
                body: "\(who(accounts)) · resets \(reset)",
                // O número diz o nível: o aviso de 5% só se distingue pelo som.
                playsDefaultSound: threshold == .critical)
        case .reauthentication(let accounts):
            // As duas pedem o mesmo gesto; o título diz qual é o estado da conta.
            // Numa conta partilhada com estados diferentes, diz o do primeiro
            // pool que o aviso nomeia.
            let needsSignIn = accounts.first?.state == .needsReauthentication
            return NotificationText(
                title: needsSignIn ? "Needs reauthentication" : "Token expired",
                body: who(accounts),
                playsDefaultSound: true)
        case .modelPause(let pause, let accounts):
            let until = CompactNumber.dayAndClock(pause.until, at: now, in: region)
            return NotificationText(
                title: "Paused for \(pause.model) until \(until)",
                body: who(accounts),
                playsDefaultSound: false)
        case .poolUnreachable(let pool):
            let since = CompactNumber.dayAndClock(unreachableSince[pool] ?? now, at: now, in: region)
            return NotificationText(
                title: "\(pool.name) unreachable",
                body: "No response since \(since)",
                playsDefaultSound: true)
        }
    }

    /// A conta e os pools que o aviso nomeia: «Claude · w…@example.com in Work»,
    /// ou «… in Personal, Work, Studio» numa conta partilhada.
    private static func who(_ accounts: [Account]) -> String {
        guard let account = accounts.first else { return "" }
        let pools = accounts.map(\.pool.name).joined(separator: ", ")
        return "\(account.provider.name) · \(account.maskedAddress) in \(pools)"
    }
}
