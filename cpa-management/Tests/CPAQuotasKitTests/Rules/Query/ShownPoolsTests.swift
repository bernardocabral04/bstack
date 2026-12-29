import Foundation
import Testing

@testable import CPAQuotasKit

private func read(_ listing: PoolListing, as status: PoolReadStatus = .read) -> PoolState {
    PoolState(status: status, lastReading: listing, lastReadAt: queryNow)
}

private func state(_ pools: [Pool: PoolState], shared: [SharedAccount] = []) -> RefreshState {
    RefreshState(pools: pools, lastRefreshAt: queryNow, lastAttempt: nil, sharedAccounts: shared)
}

@Suite("A ordem das linhas")
struct OrderTests {
    @Test("Os pools vêm por Personal, Work, Studio")
    func pools() {
        let shown = state([
            .studio: read(listing(.studio)),
            .personal: read(listing(.personal)),
            .work: read(listing(.work)),
        ]).shownPools(at: queryNow)

        #expect(shown.map(\.pool) == [.personal, .work, .studio])
    }

    @Test("Os providers vêm por Claude e depois Codex")
    func providers() throws {
        let pool = listing(
            .work,
            account("c…@example.com", provider: .codex),
            account("a…@example.com", provider: .claude))

        let shown = try #require(state([.work: read(pool)]).shownPools(at: queryNow).first)

        #expect(shown.providers.map(\.provider) == [.claude, .codex])
    }

    @Test("Um provider sem contas no pool não tem linha")
    func providerWithoutAccounts() throws {
        let shown = try #require(state([.work: read(listing(.work, account()))]).shownPools(at: queryNow).first)

        #expect(shown.providers.map(\.provider) == [.claude])
    }

    @Test("As contas vêm pela prioridade, da mais alta para a mais baixa")
    func accountsByPriority() {
        let pool = listing(
            .work,
            account("a…@example.com", priority: 1),
            account("b…@example.com", priority: 3),
            account("c…@example.com", priority: 2))

        #expect(pool.orderedAccounts(of: .claude).map(\.maskedAddress) == [
            "b…@example.com", "c…@example.com", "a…@example.com",
        ])
    }

    @Test("Em empate de prioridade, pelo endereço mascarado")
    func tieByMaskedAddress() {
        let pool = listing(
            .work,
            account("c…@example.com", priority: 2),
            account("a…@example.org", priority: 2),
            account("z…@example.com", priority: 5),
            account("a…@example.com", priority: 2))

        #expect(pool.orderedAccounts(of: .claude).map(\.maskedAddress) == [
            "z…@example.com", "a…@example.com", "a…@example.org", "c…@example.com",
        ])
    }

    @Test("No Codex, como no Claude: pela prioridade, com o 0 entre as positivas e as negativas, e pelo endereço mascarado em empate")
    func codexByPriority() {
        let pool = listing(
            .work,
            account("d…@example.com", provider: .codex, priority: -1),
            account("c…@example.com", provider: .codex),
            account("a…@example.com", provider: .codex, priority: 4),
            account("b…@example.com", provider: .codex, priority: 9),
            account("a…@example.org", provider: .codex))

        #expect(pool.orderedAccounts(of: .codex).map(\.maskedAddress) == [
            "b…@example.com", "a…@example.com", "a…@example.org", "c…@example.com", "d…@example.com",
        ])
    }

    @Test("A ordem não depende da ordem em que a resposta trouxe as contas")
    func stable() {
        let first = account("a…@example.com", priority: 2, name: "claude-1")
        let second = account("a…@example.com", priority: 2, name: "claude-2")

        #expect(listing(.work, first, second).orderedAccounts(of: .claude).map(\.credentialName.value) == [
            "claude-1", "claude-2",
        ])
        #expect(listing(.work, second, first).orderedAccounts(of: .claude).map(\.credentialName.value) == [
            "claude-1", "claude-2",
        ])
    }
}

@Suite("O que a consulta mostra")
struct ShownPoolsTests {
    @Test("Antes da primeira consulta não há pools para mostrar")
    func noData() {
        #expect(RefreshState().shownPools(at: queryNow).isEmpty)
    }

    @Test("Cada pool traz o nível, como foi lido e a hora da última leitura")
    func poolFacts() throws {
        let readAt = queryNow.addingTimeInterval(-4 * minute)
        let unreachable = PoolState(
            status: .unreachable, lastReading: listing(.work, account(windows: [window("7d")])), lastReadAt: readAt)

        let shown = try #require(state([.work: unreachable]).shownPools(at: queryNow).first)

        #expect(shown.status == .unreachable)
        #expect(shown.level == .critical)
        #expect(shown.lastReadAt == readAt)
        #expect(shown.providers.map(\.total.text) == ["62% of 100%"])
    }

    @Test("Um pool sem acesso não mostra contas")
    func noAccess() throws {
        let noKey = PoolState(status: .noAccess(.noKey), lastReading: nil, lastReadAt: nil)

        let shown = try #require(state([.work: noKey]).shownPools(at: queryNow).first)

        #expect(shown.status == .noAccess(.noKey))
        #expect(shown.level == .attention)
        #expect(shown.providers.isEmpty)
    }

    @Test("Sem dados atuais, os pools ficam e o nível de todos é noCurrentData")
    func noCurrentData() {
        let old = RefreshState(
            pools: [.work: read(listing(.work, account(windows: [window("7d")])))],
            lastRefreshAt: queryNow.addingTimeInterval(-11 * minute))

        let shown = old.shownPools(at: queryNow)

        #expect(shown.map(\.level) == [.noCurrentData])
        #expect(shown.first?.providers.map(\.total.text) == ["62% of 100%"])
    }

    @Test("Cada provider traz o total e as contas pela ordem, cada uma com as janelas que mostra")
    func providerRows() throws {
        let pool = listing(
            .work,
            account(
                "b…@example.com", priority: 1,
                windows: [window("7d", remaining: 44), window("5h", duration: 5 * hour, remaining: 90, resetIn: hour)]),
            account("a…@example.com", priority: 2, windows: [window("7d", remaining: 62)]),
            account("d…@example.com", state: .disabled, windows: [window("7d", remaining: 10)]))

        let claude = try #require(state([.work: read(pool)]).shownPools(at: queryNow).first?.providers.first)

        #expect(claude.total.text == "106% of 200%")
        #expect(claude.accounts.map(\.account.maskedAddress) == ["a…@example.com", "b…@example.com", "d…@example.com"])
        #expect(claude.accounts.map { $0.windows.map(\.label) } == [["7d"], ["5h", "7d"], ["7d"]])
    }

    @Test("A conta partilhada mostra-se em cada pool com a mesma medição e diz os outros pools")
    func sharedAccount() {
        func shared(_ pool: Pool, _ remaining: Double, observedAgo: TimeInterval) -> Account {
            account(
                "s…@example.com", pool: pool, name: "claude-shared",
                windows: [window("7d", remaining: remaining, observedAgo: observedAgo)])
        }
        let refreshed = state(
            [
                .personal: read(listing(.personal, shared(.personal, 70, observedAgo: hour))),
                .work: read(listing(.work, shared(.work, 55, observedAgo: minute), account("b…@example.com"))),
                .studio: read(listing(.studio, shared(.studio, 90, observedAgo: 2 * hour))),
            ],
            shared: [
                SharedAccount(
                    provider: .claude, credentialName: CredentialName("claude-shared"),
                    pools: [.personal, .work, .studio])
            ])

        let rows = refreshed.shownPools(at: queryNow).flatMap(\.providers).flatMap(\.accounts)
        let sharedRows = rows.filter { $0.account.maskedAddress == "s…@example.com" }

        #expect(sharedRows.map { $0.windows.map(\.remainingPercent) } == [[55], [55], [55]])
        #expect(sharedRows.map(\.sharedWith) == [[.work, .studio], [.personal, .studio], [.personal, .work]])
        #expect(rows.first { $0.account.maskedAddress == "b…@example.com" }?.sharedWith == [])
        #expect(refreshed.shownPools(at: queryNow).map { $0.providers.first?.total.text } == [
            "55% of 100%", "at least 55% of 200%", "55% of 100%",
        ])
    }

    @Test("As linhas envelhecem com a hora dada")
    func agesWithTheGivenTime() throws {
        let refreshed = state([.work: read(listing(.work, account(windows: [window("7d", resetIn: 2 * hour)])))])

        let later = try #require(refreshed.shownPools(at: queryNow.addingTimeInterval(3 * hour)).first)

        #expect(later.providers.first?.accounts.first?.windows.map(\.state) == [.resetWithoutReading])
        #expect(later.providers.first?.total == .noReading)
    }
}
