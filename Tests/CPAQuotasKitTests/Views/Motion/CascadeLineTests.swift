import Foundation
import Testing

@testable import CPAQuotasKit

// A cascata de abertura percorre as linhas com número, de cima a baixo: o total
// de cada provider e as janelas das contas que podem servir. Dados fictícios.

private let now = Date(timeIntervalSince1970: 1_797_443_880)

private func window(_ name: String, hours: Double) -> QuotaWindow {
    QuotaWindow(
        name: name, kind: .general, duration: hours * 3600, reset: now.addingTimeInterval(3600),
        reading: Reading(remainingPercent: 50, observedAt: now.addingTimeInterval(-60)))
}

private func account(_ name: String, _ provider: Provider, state: AccountState = .active, windows: Int) -> ShownAccount {
    let all = [window("5h", hours: 5), window("7d", hours: 168)]
    let account = Account(
        pool: .personal, provider: provider, id: CredentialID(name), credentialName: CredentialName(name),
        identityHash: AccountHash(hex: name), maskedAddress: "a…@example.com", state: state, priority: 0,
        modelPauses: [], windows: Array(all.prefix(windows)))
    return ShownAccount(account: account, sharedWith: [], windows: account.shownWindows(at: now))
}

private func pool(_ pool: Pool, _ providers: [ShownProvider]) -> ShownPool {
    ShownPool(pool: pool, status: .read, level: .normal, lastReadAt: now, providers: providers)
}

private func provider(_ provider: Provider, _ accounts: [ShownAccount]) -> ShownProvider {
    ShownProvider(provider: provider, total: .noReading, accounts: accounts)
}

@Suite("A ordem das linhas na cascata de abertura")
struct CascadeLineTests {
    @Test("Uma conta que pode servir entra com uma linha por janela; a que não pode, com nenhuma")
    func accountsCountTheirWindowRows() {
        #expect(account("a", .claude, windows: 2).cascadeLineCount == 2)
        #expect(account("b", .claude, windows: 0).cascadeLineCount == 0)
        // As últimas medições só se veem a pedido: não entram na cascata.
        #expect(account("c", .claude, state: .tokenExpired, windows: 2).cascadeLineCount == 0)
    }

    @Test("Um provider entra com a linha do total e as das suas contas, e um pool com as dos seus providers")
    func providersAndPoolsAddUp() {
        let claude = provider(.claude, [account("a", .claude, windows: 2), account("b", .claude, state: .disabled, windows: 1)])
        let codex = provider(.codex, [account("c", .codex, windows: 1)])
        #expect(claude.cascadeLineCount == 3)
        #expect(codex.cascadeLineCount == 2)
        #expect(pool(.personal, [claude, codex]).cascadeLineCount == 5)
        #expect(pool(.work, []).cascadeLineCount == 0)
    }

    @Test("As linhas contam-se de cima a baixo pelo painel inteiro, e cada parte sabe onde começa")
    func linesAreCountedDownTheWholePanel() {
        let personal = pool(.personal, [
            provider(.claude, [account("a", .claude, windows: 2)]), provider(.codex, [account("c", .codex, windows: 1)]),
        ])
        let work = pool(.work, [])
        let studio = pool(.studio, [provider(.claude, [account("g", .claude, windows: 1)])])

        let starts = CascadeLine.starts(of: [personal, work, studio])
        #expect(starts == [
            CascadeLine(index: 0, count: 7), CascadeLine(index: 5, count: 7), CascadeLine(index: 5, count: 7),
        ])

        // Dentro do primeiro pool: o total Claude, as duas janelas, o total Codex.
        let providers = starts[0].starts(ofPartsWith: personal.providers.map(\.cascadeLineCount))
        #expect(providers == [CascadeLine(index: 0, count: 7), CascadeLine(index: 3, count: 7)])
        #expect(providers[0].advanced(by: 2) == CascadeLine(index: 2, count: 7))
    }

    @Test("O atraso de uma linha é o que a tabela «Movimento» dá ao seu lugar")
    func theDelayFollowsThePlace() {
        #expect(CascadeLine(index: 0, count: 7).delay == 0)
        #expect((CascadeLine(index: 2, count: 7).delay * 1000).rounded() == 90)
        #expect((CascadeLine(index: 30, count: 31).delay * 1000).rounded() == 600)
    }
}
