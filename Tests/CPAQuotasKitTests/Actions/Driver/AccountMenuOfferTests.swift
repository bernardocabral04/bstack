import Foundation
import Testing

@testable import CPAQuotasKit

// O que o menu da conta oferece, pelo que as regras dizem de uma conta e pelo
// modo em que a app corre. As contas são fictícias.

private let allCommands: Set<AccountCommand> = [.reauthenticate, .disable, .enable, .changePriorities]

@Suite("O que o menu da conta oferece")
struct AccountMenuOfferTests {
    private let active = actionAccount("w…@example.com", priority: 2)
    private let other = actionAccount("d…@example.org", priority: 1)

    private func offer(
        for account: Account,
        among accounts: [Account]? = nil,
        version: CPAVersion? = currentVersion,
        unreadable: Int = 0,
        as status: PoolReadStatus = .read,
        mode: AccountMenuOffer.Mode = .live(offered: allCommands)
    ) -> AccountMenuOffer {
        let listing = actionListing(.work, version: version, unreadable: unreadable, accounts ?? [account, other])
        let state = storeState([.work: stored(listing, as: status)])
        return AccountMenuOffer(state.commands(for: account), mode: mode)
    }

    @Test("Os comandos vêm por extenso: «Disable…» e, depois de um separador, «Change Priorities…»")
    func anActiveAccount() {
        let offer = offer(for: active)

        #expect(offer.items.map(\.title) == ["Disable…", "Change Priorities…"])
        #expect(offer.items.map(\.followsSeparator) == [false, true])
        #expect(offer.items.allSatisfy { $0.isEnabled && $0.reason == nil })
        #expect(offer.poolReason == nil)
    }

    @Test("Uma conta desativada tem «Enable…» no lugar de «Disable…»")
    func aDisabledAccount() {
        let disabled = actionAccount("k…@example.org", state: .disabled)

        #expect(offer(for: disabled, among: [disabled, other]).items.map(\.title) == ["Enable…", "Change Priorities…"])
    }

    @Test("Uma conta a reautenticar tem «Reauthenticate…» em primeiro lugar")
    func anAccountAwaitingReauthentication() {
        let expired = actionAccount("r…@example.org", state: .tokenExpired)

        #expect(
            offer(for: expired, among: [expired, other]).items.map(\.title) == [
                "Reauthenticate…", "Disable…", "Change Priorities…",
            ])
    }

    @Test("Com uma só conta do provider no pool não há «Change Priorities…», nem separador")
    func aSingleAccountOfTheProvider() {
        let offer = offer(for: active, among: [active])

        #expect(offer.items.map(\.title) == ["Disable…"])
        #expect(offer.items.map(\.followsSeparator) == [false])
    }

    @Test("Um comando indisponível só para essa conta fica apagado, com a razão por baixo")
    func aCommandUnavailableForThisAccount() {
        let expired = actionAccount("r…@example.org", state: .tokenExpired)
        let old = CPAVersion(major: 8, minor: 0, patch: 50)

        let offer = offer(for: expired, among: [expired, other], version: old)

        let reauthenticate = offer.items[0]
        #expect(reauthenticate.title == "Reauthenticate…")
        #expect(!reauthenticate.isEnabled)
        #expect(reauthenticate.reason == "Requires CLIProxyAPI 8.0.53 in Work")
        // Os outros comandos dessa conta continuam disponíveis.
        #expect(offer.items.dropFirst().allSatisfy { $0.isEnabled && $0.reason == nil })
        #expect(offer.poolReason == nil)
    }

    @Test("Uma conta com o `name` repetido tem os comandos apagados, cada um com a razão por baixo")
    func aDuplicatedAccount() {
        let offer = offer(for: active, among: [active, active, other])

        #expect(offer.items.allSatisfy { !$0.isEnabled && $0.reason == "Duplicate account in Work" })
        #expect(offer.poolReason == nil)
    }

    @Test(
        "Uma razão que vale para o pool inteiro vem uma só vez, no fim, com todos os comandos apagados",
        arguments: [
            (PoolReadStatus.unreachable, 0, Optional(currentVersion), "Work unreachable"),
            (.partial, 1, Optional(currentVersion), "Work incomplete"),
            (.read, 0, nil, "Unknown CLIProxyAPI version in Work"),
        ])
    func aReasonForTheWholePool(status: PoolReadStatus, unreadable: Int, version: CPAVersion?, reason: String) {
        let offer = offer(for: active, version: version, unreadable: unreadable, as: status)

        #expect(!offer.items.isEmpty)
        #expect(offer.items.allSatisfy { !$0.isEnabled && $0.reason == nil })
        #expect(offer.poolReason == reason)
    }

    @Test("Com dados fictícios os comandos aparecem todos apagados, com «Unavailable with sample data»")
    func sampleData() {
        let expired = actionAccount("r…@example.org", state: .tokenExpired)

        let offer = offer(for: expired, among: [expired, other], mode: .sampleData)

        #expect(offer.items.map(\.title) == ["Reauthenticate…", "Disable…", "Change Priorities…"])
        #expect(offer.items.allSatisfy { !$0.isEnabled && $0.reason == nil })
        #expect(offer.poolReason == "Unavailable with sample data")
    }

    @Test("Com dados fictícios, a razão é a dos dados fictícios mesmo num pool que deixou de responder")
    func sampleDataInAnUnreachablePool() {
        #expect(offer(for: active, as: .unreachable, mode: .sampleData).poolReason == "Unavailable with sample data")
    }

    @Test("Na app só se oferece o comando que algum lugar de ação conduz")
    func onlyTheCommandsASlotDrives() {
        let expired = actionAccount("r…@example.org", state: .tokenExpired)

        let offer = offer(for: expired, among: [expired, other], mode: .live(offered: [.disable, .enable]))

        #expect(offer.items.map(\.title) == ["Disable…"])
        #expect(offer.items.map(\.followsSeparator) == [false])
    }

    @Test("Sem nenhum comando a oferecer, o menu não tem nada: nem a razão do pool")
    func nothingToOffer() {
        let offer = offer(for: active, as: .unreachable, mode: .live(offered: []))

        #expect(offer.items.isEmpty)
        #expect(offer.poolReason == nil)
        #expect(offer.isEmpty)
    }

    @Test("«Change Priorities…» sozinho não leva separador antes")
    func changePrioritiesAlone() {
        let offer = offer(for: active, mode: .live(offered: [.changePriorities]))

        #expect(offer.items.map(\.title) == ["Change Priorities…"])
        #expect(offer.items.map(\.followsSeparator) == [false])
    }
}
