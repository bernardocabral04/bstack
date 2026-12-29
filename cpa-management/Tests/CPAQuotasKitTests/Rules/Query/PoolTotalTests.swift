import Foundation
import Testing

@testable import CPAQuotasKit

@Suite("O total do pool")
struct PoolTotalTests {
    private func sum(_ total: PoolTotal?) throws -> PoolTotal.Sum {
        guard case .sum(let sum) = total else { throw TotalTestFailure.notASum }
        return sum
    }

    @Test("É a soma da quota restante da janela geral de 7 dias, com o máximo a 100% por conta")
    func sumsTheSevenDayWindow() throws {
        let pool = listing(
            .work,
            account("a…@example.com", windows: [window("7d", remaining: 62)]),
            account("b…@example.com", windows: [window("7d", remaining: 44)]))

        let total = try sum(pool.total(of: .claude, at: queryNow))

        #expect(total.remainingPercent == 106)
        #expect(total.maximumPercent == 200)
        #expect(total.isAtLeast == false)
        #expect(total.containsOldReading == false)
        #expect(pool.total(of: .claude, at: queryNow)?.text == "106% of 200%")
    }

    @Test("Só conta a janela geral de 7 dias: nem a de 5 horas nem a por modelo")
    func onlyTheGeneralSevenDayWindow() throws {
        let pool = listing(
            .work,
            account(windows: [
                window("5h", duration: 5 * hour, remaining: 90, resetIn: hour),
                window("7d", remaining: 30),
                window("7d_oi", kind: .perModel, remaining: 80),
            ]))

        #expect(try sum(pool.total(of: .claude, at: queryNow)).remainingPercent == 30)
    }

    @Test("Cada provider tem o seu total")
    func perProvider() throws {
        let pool = listing(
            .work,
            account("a…@example.com", windows: [window("7d", remaining: 62)]),
            account("c…@example.com", provider: .codex, windows: [window("secondary", remaining: 15)]))

        #expect(try sum(pool.total(of: .claude, at: queryNow)).remainingPercent == 62)
        #expect(try sum(pool.total(of: .codex, at: queryNow)).remainingPercent == 15)
    }

    @Test("Um provider sem contas no pool não tem total")
    func noAccounts() {
        #expect(listing(.work, account()).total(of: .codex, at: queryNow) == nil)
    }

    @Test("Uma medição antiga entra na soma e marca o total")
    func oldReadingCounts() throws {
        let pool = listing(
            .work,
            account("a…@example.com", windows: [window("7d", remaining: 62)]),
            account("b…@example.com", windows: [window("7d", remaining: 44, observedAgo: 2 * day)]))

        let total = try sum(pool.total(of: .claude, at: queryNow))

        #expect(total.remainingPercent == 106)
        #expect(total.containsOldReading)
        #expect(total.isAtLeast == false)
    }

    @Test("Uma conta reposta sem leitura fica fora da soma e dentro do máximo, e o total passa a «at least»")
    func resetWithoutReading() throws {
        let pool = listing(
            .work,
            account("a…@example.com", windows: [window("7d", remaining: 4)]),
            account("b…@example.com", windows: [window("7d", remaining: 80, resetIn: -hour)]))

        let total = try sum(pool.total(of: .claude, at: queryNow))

        #expect(total.remainingPercent == 4)
        #expect(total.maximumPercent == 200)
        #expect(total.isAtLeast)
        #expect(pool.total(of: .claude, at: queryNow)?.text == "at least 4% of 200%")
    }

    @Test("Uma conta sem medição nessa janela fica fora da soma e dentro do máximo")
    func noReadingInTheWindow() throws {
        let pool = listing(
            .work,
            account("a…@example.com", windows: [window("7d", remaining: 34)]),
            account("b…@example.com", windows: [window("5h", duration: 5 * hour, remaining: 80, resetIn: hour)]))

        let total = try sum(pool.total(of: .claude, at: queryNow))

        #expect(total.remainingPercent == 34)
        #expect(total.maximumPercent == 200)
        #expect(total.isAtLeast)
    }

    @Test("Uma medição com mais de 7 dias já não se mostra, e a conta fica sem medição no total")
    func readingOlderThanSevenDays() throws {
        let pool = listing(
            .work,
            account("a…@example.com", windows: [window("7d", remaining: 34)]),
            account("b…@example.com", windows: [window("7d", remaining: 80, observedAgo: 8 * day, resetIn: hour)]))

        let total = try sum(pool.total(of: .claude, at: queryNow))

        #expect(total.remainingPercent == 34)
        #expect(total.isAtLeast)
    }

    @Test(
        "Uma conta que não pode servir sai do total: nem na soma nem no máximo",
        arguments: [
            AccountState.disabled, .needsReauthentication, .tokenExpired, .unavailable, .error, .unknown,
        ])
    func cannotServe(state: AccountState) throws {
        let pool = listing(
            .work,
            account("a…@example.com", windows: [window("7d", remaining: 62)]),
            account("b…@example.com", state: state, windows: [window("7d", remaining: 44)]))

        let total = try sum(pool.total(of: .claude, at: queryNow))

        #expect(total.remainingPercent == 62)
        #expect(total.maximumPercent == 100)
        #expect(total.isAtLeast == false)
    }

    @Test("Uma conta ilegível não entra na soma nem no máximo")
    func unreadable() throws {
        let pool = listing(.work, unreadable: 1, account(windows: [window("7d", remaining: 62)]))

        let total = try sum(pool.total(of: .claude, at: queryNow))

        #expect(total.remainingPercent == 62)
        #expect(total.maximumPercent == 100)
        #expect(total.isAtLeast == false)
    }

    @Test("Quando nenhuma conta do provider pode servir, o total diz «No account can serve»")
    func noAccountCanServe() {
        let pool = listing(
            .work,
            account("a…@example.com", state: .tokenExpired, windows: [window("7d", remaining: 62)]),
            account("b…@example.com", state: .disabled))

        #expect(pool.total(of: .claude, at: queryNow) == .noAccountCanServe)
        #expect(pool.total(of: .claude, at: queryNow)?.text == "No account can serve")
    }

    @Test("Quando nenhuma conta que pode servir tem medição nessa janela, o total é «No reading»")
    func noReadingAtAll() {
        let pool = listing(.work, account("a…@example.com"), account("b…@example.com"))

        #expect(pool.total(of: .claude, at: queryNow) == .noReading)
        #expect(pool.total(of: .claude, at: queryNow)?.text == "No reading")
    }

    @Test("Quando todas estão repostas sem leitura, o total é «No reading»")
    func allReset() {
        let pool = listing(
            .work,
            account("a…@example.com", windows: [window("7d", remaining: 62, resetIn: -hour)]),
            account("b…@example.com", windows: [window("7d", remaining: 44, resetIn: -minute)]))

        #expect(pool.total(of: .claude, at: queryNow) == .noReading)
    }

    @Test("Com contas sem medição e contas repostas sem leitura, o total é «No reading»")
    func mixedWithoutNumber() {
        let pool = listing(
            .work,
            account("a…@example.com"),
            account("b…@example.com", windows: [window("7d", remaining: 44, resetIn: -minute)]))

        #expect(pool.total(of: .claude, at: queryNow) == .noReading)
    }

    @Test("Basta uma conta com número para o total voltar a «at least»")
    func oneNumberIsEnough() {
        let pool = listing(
            .work,
            account("a…@example.com"),
            account("b…@example.com", windows: [window("7d", remaining: 34)]))

        #expect(pool.total(of: .claude, at: queryNow)?.text == "at least 34% of 200%")
    }

    @Test("A mesma credencial duas vezes no mesmo pool conta uma só vez")
    func oncePerPool() throws {
        let twice = account("a…@example.com", windows: [window("7d", remaining: 62)])
        let pool = listing(.work, twice, twice)

        let total = try sum(pool.total(of: .claude, at: queryNow))

        #expect(total.remainingPercent == 62)
        #expect(total.maximumPercent == 100)
    }

    @Test(
        "O total sinaliza pelos limiares: nos 20% ou menos é atenção, e nos 5% ou menos crítico",
        arguments: [(12.0, 30.0, QuotaLevel.normal), (12, 8, .attention), (3, 2, .critical), (0, 0, .critical)])
    func level(first: Double, second: Double, level: QuotaLevel) throws {
        let pool = listing(
            .work,
            account("a…@example.com", windows: [window("7d", remaining: first)]),
            account("b…@example.com", windows: [window("7d", remaining: second)]))

        #expect(try sum(pool.total(of: .claude, at: queryNow)).level == level)
    }

    @Test("O nível vem da soma, e não do inteiro escrito: 20,4 escreve-se «20%» e não sinaliza")
    func levelFromTheSum() throws {
        let above = listing(.work, account(windows: [window("7d", remaining: 20.4)]))
        let critical = listing(.work, account(windows: [window("7d", remaining: 5.4)]))

        #expect(above.total(of: .claude, at: queryNow)?.text == "20% of 100%")
        #expect(try sum(above.total(of: .claude, at: queryNow)).level == .normal)
        #expect(critical.total(of: .claude, at: queryNow)?.text == "5% of 100%")
        #expect(try sum(critical.total(of: .claude, at: queryNow)).level == .attention)
    }

    @Test("O nível do total conta as medições antigas, tal como o total as mostra")
    func levelIncludesOldReadings() throws {
        let pool = listing(.work, account(windows: [window("7d", remaining: 12, observedAgo: 2 * day)]))

        #expect(try sum(pool.total(of: .claude, at: queryNow)).level == .attention)
    }

    @Test("Um total «at least» não sinaliza por quota")
    func atLeastHasNoLevel() throws {
        let pool = listing(
            .work,
            account("a…@example.com", windows: [window("7d", remaining: 4)]),
            account("b…@example.com"))

        #expect(try sum(pool.total(of: .claude, at: queryNow)).level == nil)
    }

    @Test("O total passa de 100% e escreve-se em inteiros")
    func text() {
        let pool = listing(
            .work,
            account("a…@example.com", windows: [window("7d", remaining: 99.6)]),
            account("b…@example.com", windows: [window("7d", remaining: 0.2)]),
            account("c…@example.com", windows: [window("7d", remaining: 51)]))

        #expect(pool.total(of: .claude, at: queryNow)?.text == "151% of 300%")
    }
}

private enum TotalTestFailure: Error {
    case notASum
}

@Suite("A conta partilhada no total")
struct SharedAccountTotalTests {
    /// A mesma credencial Claude nos três pools, com medições de horas diferentes.
    private func shared(_ pool: Pool, remaining: Double, observedAgo: TimeInterval) -> Account {
        account(
            "s…@example.com", pool: pool, name: "claude-shared",
            windows: [window("7d", remaining: remaining, observedAgo: observedAgo)])
    }

    @Test("Conta em cada pool onde está, sempre com a medição mais recente de todos os pools")
    func sameReadingEverywhere() {
        let listings = SharedReadings.applied(to: [
            listing(.personal, shared(.personal, remaining: 70, observedAgo: hour)),
            listing(
                .work,
                shared(.work, remaining: 55, observedAgo: 5 * minute),
                account("b…@example.com", windows: [window("7d", remaining: 40)])),
            listing(.studio, shared(.studio, remaining: 90, observedAgo: 3 * hour)),
        ])

        #expect(listings.map { $0.total(of: .claude, at: queryNow)?.text } == [
            "55% of 100%", "95% of 200%", "55% of 100%",
        ])
    }

    @Test("Uma janela que só um pool mediu vale em todos os pools onde a conta está")
    func windowSeenInOnePool() {
        let listings = SharedReadings.applied(to: [
            listing(.personal, account("s…@example.com", pool: .personal, name: "claude-shared")),
            listing(.work, shared(.work, remaining: 55, observedAgo: 5 * minute)),
        ])

        #expect(listings.map { $0.total(of: .claude, at: queryNow)?.text } == ["55% of 100%", "55% of 100%"])
    }

    @Test("A conta continua a ser a de cada pool: só as medições se partilham")
    func keepsEachPoolsAccount() {
        let listings = SharedReadings.applied(to: [
            listing(.personal, shared(.personal, remaining: 70, observedAgo: hour)),
            listing(.work, shared(.work, remaining: 55, observedAgo: 5 * minute)),
        ])

        #expect(listings.map(\.pool) == [.personal, .work])
        #expect(listings.flatMap(\.accounts).map(\.pool) == [.personal, .work])
        #expect(listings.flatMap(\.accounts).map(\.identityHash.hex) == [
            "hash-Personal-claude-shared", "hash-Work-claude-shared",
        ])
    }

    @Test("O mesmo endereço com outra credencial não partilha medições")
    func sameAddressOtherCredential() {
        let listings = SharedReadings.applied(to: [
            listing(
                .personal,
                account(
                    "s…@example.com", pool: .personal, name: "claude-1",
                    windows: [window("7d", remaining: 70, observedAgo: hour)])),
            listing(
                .work,
                account(
                    "s…@example.com", pool: .work, name: "claude-2",
                    windows: [window("7d", remaining: 55, observedAgo: minute)])),
        ])

        #expect(listings.map { $0.total(of: .claude, at: queryNow)?.text } == ["70% of 100%", "55% of 100%"])
    }

    @Test("O mesmo name em providers diferentes não partilha medições")
    func otherProvider() {
        let listings = SharedReadings.applied(to: [
            listing(
                .personal,
                account(pool: .personal, name: "same", windows: [window("7d", remaining: 70, observedAgo: hour)])),
            listing(
                .work,
                account(
                    pool: .work, provider: .codex, name: "same",
                    windows: [window("secondary", remaining: 55, observedAgo: minute)])),
        ])

        #expect(listings[0].total(of: .claude, at: queryNow)?.text == "70% of 100%")
        #expect(listings[1].total(of: .codex, at: queryNow)?.text == "55% of 100%")
    }
}
