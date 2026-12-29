import Foundation
import Testing

@testable import CPAQuotasKit

@Suite("As janelas, lidas dos cabeçalhos do provider")
struct WindowHeadersTests {
    private func windows(
        provider: String = "claude",
        quota: String,
        modelQuotas: String? = nil
    ) throws -> [QuotaWindow] {
        var replaced = ["quota": quota]
        if let modelQuotas { replaced["model_quotas"] = modelQuotas }
        let listing = try listing(listingBody(accountJSON(provider: provider, replacing: replaced)))
        #expect(listing.unreadableAccountCount == 0)
        return try #require(listing.accounts.first).windows
    }

    private func group(_ observedAt: String?, _ signals: [String: String]) -> String {
        let headers = signals.keys.sorted().map { "\"\($0)\": \"\(signals[$0]!)\"" }.joined(separator: ", ")
        let observed = observedAt.map { "\"observed_at\": \"\($0)\", " } ?? ""
        return "{\(observed)\"signals\": {\(headers)}}"
    }

    private func isClose(_ value: Double, _ expected: Double) -> Bool {
        abs(value - expected) < 1e-9
    }

    // MARK: Claude

    @Test("no Claude, cada janela sai dos cabeçalhos de utilização e de reposição, como quota restante")
    func claudeWindows() throws {
        let ana = try listing(listingFixture("pool")).accounts[0]
        let byName = Dictionary(uniqueKeysWithValues: ana.windows.map { ($0.name, $0) })

        #expect(Set(byName.keys) == ["5h", "7d", "7d_oi"])

        let fiveHours = try #require(byName["5h"])
        #expect(fiveHours.kind == .general)
        #expect(fiveHours.duration == 18_000)
        #expect(fiveHours.reset == instant("2026-12-16T15:40:00Z"))
        #expect(fiveHours.reading.observedAt == instant("2026-12-16T11:30:00Z"))
        #expect(isClose(fiveHours.reading.remainingPercent, 62))

        let perModel = try #require(byName["7d_oi"])
        #expect(perModel.kind == .perModel)
        #expect(perModel.duration == 604_800)
        #expect(perModel.reset == instant("2026-12-19T09:00:00Z"))
        #expect(perModel.reading.observedAt == instant("2026-12-16T11:45:00Z"))
        #expect(isClose(perModel.reading.remainingPercent, 75))
    }

    @Test("por janela vale a medição mais recente, entre quota e cada model_quotas")
    func mostRecentReadingWinsPerWindow() throws {
        // Na fixture, o `7d` de `model_quotas` (11:45, 43%) é mais recente do que o de `quota` (11:30, 44%).
        let ana = try listing(listingFixture("pool")).accounts[0]
        let sevenDays = try #require(ana.windows.first { $0.name == "7d" })

        #expect(sevenDays.kind == .general)
        #expect(sevenDays.duration == 604_800)
        #expect(sevenDays.reading.observedAt == instant("2026-12-16T11:45:00Z"))
        #expect(isClose(sevenDays.reading.remainingPercent, 43))

        // E ao contrário: a de `quota` vale quando é ela a mais recente, com a sua reposição.
        let windows = try windows(
            quota: group("2026-12-16T11:50:00Z", [
                "anthropic-ratelimit-unified-7d-utilization": "0.9",
                "anthropic-ratelimit-unified-7d-reset": "1797670800",
            ]),
            modelQuotas: "{\"claude-opus-5\": "
                + group("2026-12-16T09:00:00Z", [
                    "anthropic-ratelimit-unified-7d-utilization": "0.1",
                    "anthropic-ratelimit-unified-7d-reset": "1797579900",
                ])
                + ", \"claude-sonnet-5\": "
                + group("2026-12-16T11:49:59Z", [
                    "anthropic-ratelimit-unified-7d-utilization": "0.2",
                    "anthropic-ratelimit-unified-7d-reset": "1797579900",
                ]) + "}"
        )
        #expect(windows.count == 1)
        #expect(isClose(windows[0].reading.remainingPercent, 10))
        #expect(windows[0].reading.observedAt == instant("2026-12-16T11:50:00Z"))
        #expect(windows[0].reset == instant("2026-12-19T09:00:00Z"))
    }

    @Test("num empate de horas vale a medição de quota, e não a de um modelo")
    func tieGoesToTheAccountQuota() throws {
        let windows = try windows(
            quota: group("2026-12-16T11:30:00Z", [
                "anthropic-ratelimit-unified-7d-utilization": "0.4",
                "anthropic-ratelimit-unified-7d-reset": "1797670800",
            ]),
            modelQuotas: "{\"claude-opus-5\": "
                + group("2026-12-16T11:30:00Z", [
                    "anthropic-ratelimit-unified-7d-utilization": "0.7",
                    "anthropic-ratelimit-unified-7d-reset": "1797670800",
                ]) + "}"
        )

        #expect(windows.count == 1)
        #expect(windows.first.map { isClose($0.reading.remainingPercent, 60) } == true)
    }

    @Test("dois cabeçalhos que só diferem nas maiúsculas são uma só janela")
    func headersDifferingOnlyInCaseAreOneWindow() throws {
        let windows = try windows(
            quota: group("2026-12-16T11:30:00Z", [
                "anthropic-ratelimit-unified-7d-utilization": "0.4",
                "Anthropic-Ratelimit-Unified-7d-Utilization": "0.4",
                "anthropic-ratelimit-unified-7d-reset": "1797670800",
                "Anthropic-Ratelimit-Unified-7D-Reset": "1797670800",
            ])
        )

        #expect(windows.count == 1)
        #expect(windows.first?.kind == .general)
        #expect(windows.first.map { isClose($0.reading.remainingPercent, 60) } == true)
    }

    @Test("os nomes dos cabeçalhos comparam-se sem distinguir maiúsculas")
    func headerNamesIgnoreCase() throws {
        for (utilization, reset) in [
            ("anthropic-ratelimit-unified-7d-utilization", "anthropic-ratelimit-unified-7d-reset"),
            ("Anthropic-Ratelimit-Unified-7d-Utilization", "Anthropic-Ratelimit-Unified-7d-Reset"),
            ("ANTHROPIC-RATELIMIT-UNIFIED-7D-UTILIZATION", "anthropic-ratelimit-unified-7D-reset"),
        ] {
            let windows = try windows(quota: group("2026-12-16T11:30:00Z", [utilization: "0.56", reset: "1797670800"]))
            #expect(windows.count == 1)
            #expect(windows.first?.kind == .general)
            #expect(windows.first?.duration == 604_800)
            #expect(windows.first.map { isClose($0.reading.remainingPercent, 44) } == true)
        }
    }

    @Test("um nome de janela novo sai tal como vem, como desconhecido, sem falhar")
    func newWindowNameComesOutAsIs() throws {
        let windows = try windows(
            quota: group("2026-12-16T11:30:00Z", [
                "Anthropic-Ratelimit-Unified-30d_Team-Utilization": "0.2",
                "Anthropic-Ratelimit-Unified-30d_Team-Reset": "1797927300",
                "Anthropic-Ratelimit-Unified-7d-Utilization": "0.56",
                "Anthropic-Ratelimit-Unified-7d-Reset": "1797670800",
            ])
        )

        #expect(windows.map(\.name).sorted() == ["30d_Team", "7d"])
        let new = try #require(windows.first { $0.name == "30d_Team" })
        #expect(new.kind == .unknown)
        #expect(new.duration == nil)
        #expect(new.reset == instant("2026-12-22T08:15:00Z"))
        #expect(isClose(new.reading.remainingPercent, 80))
    }

    @Test("uma conta sem medição não tem janelas: sem medição não há número")
    func noReadingNoWindows() throws {
        // Depois de o pool reiniciar: `signals` vazio e sem `observed_at`.
        #expect(try windows(quota: "{\"signals\": {}}").isEmpty)
        // Cabeçalhos sem hora de observação não são uma medição.
        #expect(try windows(quota: group(nil, [
            "anthropic-ratelimit-unified-7d-utilization": "0.56",
            "anthropic-ratelimit-unified-7d-reset": "1797670800",
        ])).isEmpty)
        // Só cabeçalhos que não são de uma janela.
        #expect(try windows(quota: group("2026-12-16T11:30:00Z", [
            "Retry-After": "30",
            "Anthropic-Ratelimit-Unified-Status": "allowed",
            "Anthropic-Ratelimit-Unified-Reset": "1797670800",
            "Anthropic-Ratelimit-Unified-Representative-Claim": "five_hour",
        ])).isEmpty)
    }

    @Test(
        "uma janela a que falta um dos seus cabeçalhos, ou com um valor que não é número, não sai; as outras saem",
        arguments: [
            ["anthropic-ratelimit-unified-5h-utilization": "0.38"],
            ["anthropic-ratelimit-unified-5h-reset": "1797435600"],
            ["anthropic-ratelimit-unified-5h-utilization": "high", "anthropic-ratelimit-unified-5h-reset": "1797435600"],
            ["anthropic-ratelimit-unified-5h-utilization": "nan", "anthropic-ratelimit-unified-5h-reset": "1797435600"],
            ["anthropic-ratelimit-unified-5h-utilization": "inf", "anthropic-ratelimit-unified-5h-reset": "1797435600"],
            ["anthropic-ratelimit-unified-5h-utilization": "0.38", "anthropic-ratelimit-unified-5h-reset": "soon"],
            ["anthropic-ratelimit-unified-5h-utilization": "0.38", "anthropic-ratelimit-unified-5h-reset": "2026-12-16T15:40:00Z"],
            ["anthropic-ratelimit-unified--utilization": "0.38", "anthropic-ratelimit-unified--reset": "1797435600"],
            ["anthropic-ratelimit-unified-utilization": "0.38", "anthropic-ratelimit-unified-reset": "1797435600"],
        ]
    )
    func incompleteClaudeWindowIsSkipped(broken: [String: String]) throws {
        var signals = broken
        signals["anthropic-ratelimit-unified-7d-utilization"] = "0.56"
        signals["anthropic-ratelimit-unified-7d-reset"] = "1797670800"

        #expect(try windows(quota: group("2026-12-16T11:30:00Z", signals)).map(\.name) == ["7d"])
    }

    @Test("uma utilização acima de 1 é uma conta esgotada: 0% de quota restante")
    func overTheMaximumIsExhausted() throws {
        func remaining(_ utilization: String) throws -> Double {
            try #require(try windows(quota: group("2026-12-16T11:30:00Z", [
                "anthropic-ratelimit-unified-7d-utilization": utilization,
                "anthropic-ratelimit-unified-7d-reset": "1797670800",
            ])).first).reading.remainingPercent
        }
        #expect(try remaining("0") == 100)
        #expect(try remaining("1") == 0)
        #expect(try remaining("1.04") == 0)
        #expect(try remaining("37") == 0)
        #expect(isClose(try remaining("0.995"), 0.5))
    }

    @Test(
        "uma utilização abaixo de zero não é medição: a janela ignora-se, nunca um 100% presumido, e as outras saem",
        arguments: ["-0.2", "-0.0001", "-0.00000000000000001", "-1e-300", "-37"]
    )
    func belowZeroIsNotAReading(utilization: String) throws {
        let windows = try windows(quota: group("2026-12-16T11:30:00Z", [
            "anthropic-ratelimit-unified-5h-utilization": utilization,
            "anthropic-ratelimit-unified-5h-reset": "1797435600",
            "anthropic-ratelimit-unified-7d-utilization": "0.56",
            "anthropic-ratelimit-unified-7d-reset": "1797670800",
        ]))

        #expect(windows.map(\.name) == ["7d"])
    }

    @Test("um valor abaixo de zero não tira o lugar a uma medição mais antiga da mesma janela")
    func belowZeroDoesNotReplaceAnOlderReading() throws {
        let windows = try windows(
            quota: group("2026-12-16T11:30:00Z", [
                "anthropic-ratelimit-unified-7d-utilization": "0.56",
                "anthropic-ratelimit-unified-7d-reset": "1797670800",
            ]),
            modelQuotas: "{\"claude-opus-5\": "
                + group("2026-12-16T11:45:00Z", [
                    "anthropic-ratelimit-unified-7d-utilization": "-0.01",
                    "anthropic-ratelimit-unified-7d-reset": "1797681600",
                ]) + "}"
        )

        #expect(windows.count == 1)
        #expect(windows.first?.reading.observedAt == instant("2026-12-16T11:30:00Z"))
        #expect(windows.first.map { isClose($0.reading.remainingPercent, 44) } == true)
    }

    // MARK: Codex

    @Test("no Codex, a janela sai dos cabeçalhos de percentagem usada, de hora de reposição e de minutos; a de 0 minutos ignora-se")
    func codexWindows() throws {
        let carla = try listing(listingFixture("pool")).accounts[2]

        #expect(carla.windows.count == 1)
        let window = try #require(carla.windows.first)
        #expect(window.name == "Primary")
        #expect(window.kind == .general)
        #expect(window.duration == 604_800)
        #expect(window.reset == instant("2026-12-22T08:15:00Z"))
        #expect(window.reading.observedAt == instant("2026-12-16T11:50:00Z"))
        #expect(window.reading.remainingPercent == 37)
    }

    @Test("duas janelas Codex saem as duas, cada uma com a sua duração; um nome novo sai tal como vem, como desconhecido, com a duração que traz")
    func severalCodexWindows() throws {
        let windows = try windows(
            provider: "codex",
            quota: group("2026-12-16T11:50:00Z", [
                "x-codex-primary-used-percent": "12.5",
                "x-codex-primary-reset-at": "1797435600",
                "x-codex-primary-window-minutes": "300",
                "x-codex-secondary-used-percent": "63",
                "x-codex-secondary-reset-at": "1797927300",
                "x-codex-secondary-window-minutes": "10080",
                "x-codex-bengal-primary-used-percent": "5",
                "x-codex-bengal-primary-reset-at": "1797927300",
                "x-codex-bengal-primary-window-minutes": "43200",
                "x-codex-plan-type": "plus",
                "x-codex-secondary-over-secondary-limit-percent": "0",
                "x-codex-primary-reset-after-seconds": "13200",
            ])
        )
        let byName = Dictionary(uniqueKeysWithValues: windows.map { ($0.name, $0) })

        #expect(Set(byName.keys) == ["primary", "secondary", "bengal-primary"])
        #expect(byName["primary"]?.kind == .general)
        #expect(byName["primary"]?.duration == 18_000)
        #expect(byName["primary"]?.reading.remainingPercent == 87.5)
        #expect(byName["primary"]?.reset == instant("2026-12-16T15:40:00Z"))
        #expect(byName["secondary"]?.kind == .general)
        #expect(byName["secondary"]?.duration == 604_800)
        #expect(byName["secondary"]?.reading.remainingPercent == 37)
        #expect(byName["bengal-primary"]?.duration == 2_592_000)
        #expect(byName["bengal-primary"]?.kind == .unknown)
        #expect(byName["bengal-primary"]?.reading.remainingPercent == 95)
    }

    @Test(
        "uma janela Codex sem um dos três cabeçalhos, de 0 minutos ou com um valor que não é número não sai",
        arguments: [
            ["x-codex-primary-used-percent": "12", "x-codex-primary-reset-at": "1797435600"],
            ["x-codex-primary-used-percent": "12", "x-codex-primary-window-minutes": "300"],
            ["x-codex-primary-reset-at": "1797435600", "x-codex-primary-window-minutes": "300"],
            ["x-codex-primary-used-percent": "12", "x-codex-primary-reset-at": "1797435600", "x-codex-primary-window-minutes": "0"],
            ["x-codex-primary-used-percent": "12", "x-codex-primary-reset-at": "1797435600", "x-codex-primary-window-minutes": "-300"],
            ["x-codex-primary-used-percent": "12", "x-codex-primary-reset-at": "1797435600", "x-codex-primary-window-minutes": "5h"],
            ["x-codex-primary-used-percent": "low", "x-codex-primary-reset-at": "1797435600", "x-codex-primary-window-minutes": "300"],
            ["x-codex-primary-used-percent": "12", "x-codex-primary-reset-at": "later", "x-codex-primary-window-minutes": "300"],
        ]
    )
    func incompleteCodexWindowIsSkipped(broken: [String: String]) throws {
        var signals = broken
        signals["x-codex-secondary-used-percent"] = "63"
        signals["x-codex-secondary-reset-at"] = "1797927300"
        signals["x-codex-secondary-window-minutes"] = "10080"

        #expect(try windows(provider: "codex", quota: group("2026-12-16T11:50:00Z", signals)).map(\.name) == ["secondary"])
    }

    @Test("no Codex, uma percentagem usada acima de 100 dá 0%, e abaixo de zero a janela ignora-se")
    func codexOutOfBounds() throws {
        func remaining(primaryUsed: String) throws -> [String: Double] {
            let found = try windows(
                provider: "codex",
                quota: group("2026-12-16T11:50:00Z", [
                    "x-codex-primary-used-percent": primaryUsed,
                    "x-codex-primary-reset-at": "1797435600",
                    "x-codex-primary-window-minutes": "300",
                    "x-codex-secondary-used-percent": "63",
                    "x-codex-secondary-reset-at": "1797927300",
                    "x-codex-secondary-window-minutes": "10080",
                ])
            )
            return Dictionary(uniqueKeysWithValues: found.map { ($0.name, $0.reading.remainingPercent) })
        }

        #expect(try remaining(primaryUsed: "100") == ["primary": 0, "secondary": 37])
        #expect(try remaining(primaryUsed: "100.5") == ["primary": 0, "secondary": 37])
        #expect(try remaining(primaryUsed: "250") == ["primary": 0, "secondary": 37])
        #expect(try remaining(primaryUsed: "0") == ["primary": 100, "secondary": 37])
        #expect(try remaining(primaryUsed: "-0.5") == ["secondary": 37])
        #expect(try remaining(primaryUsed: "-0.00000000000000001") == ["secondary": 37])
        #expect(try remaining(primaryUsed: "-3") == ["secondary": 37])
    }

    @Test("cada provider lê só os seus cabeçalhos")
    func eachProviderReadsItsOwnHeaders() throws {
        let both = group("2026-12-16T11:50:00Z", [
            "anthropic-ratelimit-unified-7d-utilization": "0.56",
            "anthropic-ratelimit-unified-7d-reset": "1797670800",
            "x-codex-primary-used-percent": "63",
            "x-codex-primary-reset-at": "1797927300",
            "x-codex-primary-window-minutes": "10080",
        ])

        #expect(try windows(provider: "claude", quota: both).map(\.name) == ["7d"])
        #expect(try windows(provider: "codex", quota: both).map(\.name) == ["primary"])
    }
}
