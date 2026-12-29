import Foundation

/// As definições de região com que o relógio e as datas se escrevem. Quem chama
/// dá as do Mac; as regras nunca as leem sozinhas.
public struct RegionSettings: Hashable, Sendable {
    public let locale: Locale
    public let timeZone: TimeZone

    public init(locale: Locale, timeZone: TimeZone) {
        self.locale = locale
        self.timeZone = timeZone
    }

    /// O calendário da região, no seu fuso.
    var calendar: Calendar {
        var calendar = locale.calendar
        calendar.timeZone = timeZone
        return calendar
    }
}

/// Os números em estilo compacto, como a tabela «Números» os escreve: as
/// unidades coladas ao número, a percentagem sempre como quota restante.
public enum CompactNumber {
    private static let minute: TimeInterval = 60
    private static let hour: TimeInterval = 3600
    private static let day: TimeInterval = 86400

    /// «62%», «<1%», «100%»: inteira, sem espaço antes de «%». O total do pool
    /// pode passar de 100%.
    public static func percent(_ remaining: Double) -> String {
        if remaining > 0, remaining < 1 { return "<1%" }
        return "\(Int(max(remaining, 0).rounded()))%"
    }

    /// A duração de uma janela: «5h», «7d».
    public static func duration(_ seconds: TimeInterval) -> String {
        let minutes = Int((seconds / minute).rounded())
        if minutes > 0, minutes % (24 * 60) == 0 { return "\(minutes / (24 * 60))d" }
        if minutes > 0, minutes % 60 == 0 { return "\(minutes / 60)h" }
        return "\(minutes)m"
    }

    /// O tempo que falta até uma hora: «in 42m», «in 2h 15m», «in 3d 4h». Leva as
    /// duas unidades maiores, e a menor cai quando é zero.
    public static func timeLeft(until date: Date, at now: Date) -> String {
        let seconds = max(date.timeIntervalSince(now), 0)
        let minutes = Int(seconds / minute)
        if minutes < 1 { return "in <1m" }
        if minutes < 60 { return "in \(minutes)m" }
        if minutes < 24 * 60 { return "in " + pair(minutes / 60, "h", minutes % 60, "m") }
        return "in " + pair(minutes / (24 * 60), "d", minutes % (24 * 60) / 60, "h")
    }

    /// A idade de uma medição: «2h old», «3d old». Leva só a unidade maior.
    public static func age(of observedAt: Date, at now: Date) -> String {
        let seconds = max(now.timeIntervalSince(observedAt), 0)
        if seconds < minute { return "<1m old" }
        if seconds < hour { return "\(Int(seconds / minute))m old" }
        if seconds < day { return "\(Int(seconds / hour))h old" }
        return "\(Int(seconds / day))d old"
    }

    /// A hora: «18:40», pelo relógio da região.
    public static func clock(_ date: Date, in region: RegionSettings) -> String {
        date.formatted(style(in: region).hour().minute())
    }

    /// O dia e a hora: só a hora quando é no dia da hora dada («18:40»), o dia da
    /// semana de um a sete dias de calendário («Fri 09:00») e o dia e o mês a
    /// partir de oito («18 Dec 09:00»), pela ordem da região. A sete dias o dia
    /// da semana é o de hoje e quer dizer o da semana seguinte, porque hoje
    /// seria só a hora. Uma hora passada segue a mesma fronteira, e a sete dias
    /// o dia da semana quer dizer o da semana anterior.
    public static func dayAndClock(_ date: Date, at now: Date, in region: RegionSettings) -> String {
        let calendar = region.calendar
        let days =
            calendar.dateComponents(
                [.day], from: calendar.startOfDay(for: now), to: calendar.startOfDay(for: date)
            ).day ?? 0
        let clock = clock(date, in: region)
        if days == 0 { return clock }
        if abs(days) <= 7 { return date.formatted(style(in: region).weekday(.abbreviated)) + " " + clock }
        return date.formatted(style(in: region).day().month(.abbreviated)) + " " + clock
    }

    private static func style(in region: RegionSettings) -> Date.FormatStyle {
        Date.FormatStyle(locale: region.locale, calendar: region.calendar, timeZone: region.timeZone)
    }

    private static func pair(_ major: Int, _ majorUnit: String, _ minor: Int, _ minorUnit: String) -> String {
        minor == 0 ? "\(major)\(majorUnit)" : "\(major)\(majorUnit) \(minor)\(minorUnit)"
    }
}
