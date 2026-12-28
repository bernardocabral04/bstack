import Foundation
import Testing

@testable import CPAQuotasKit

/// Os comandos da conta quando o Work tem a listagem dada, com o estado dado.
private func commands(
    for account: Account,
    in listing: PoolListing?,
    as status: PoolReadStatus = .read
) -> AccountCommands {
    storeState([.work: stored(listing, as: status)]).commands(for: account)
}

/// Os comandos da conta num Work lido por inteiro só com ela e com as outras dadas.
private func commands(for account: Account, with others: [Account] = []) -> AccountCommands {
    commands(for: account, in: actionListing(.work, [account] + others))
}

private let other = actionAccount("b…@example.org")

@Suite("Os comandos que uma conta pode receber")
struct OfferedCommandsTests {
    @Test("Uma conta ativa sozinha no pool oferece só desativar")
    func activeAlone() {
        let offered = commands(for: actionAccount())

        #expect(offered.commands.map(\.command) == [.disable])
        #expect(offered.commands.allSatisfy { $0.isAvailable })
        #expect(offered.poolReason == nil)
    }

    @Test("Uma conta desativada oferece reativar no lugar de desativar")
    func disabled() {
        #expect(commands(for: actionAccount(state: .disabled)).commands.map(\.command) == [.enable])
    }

    @Test(
        "Uma conta a reautenticar oferece reautenticar e depois desativar",
        arguments: [AccountState.tokenExpired, .needsReauthentication])
    func awaitingReauthentication(state: AccountState) {
        let offered = commands(for: actionAccount(state: state))

        #expect(offered.commands.map(\.command) == [.reauthenticate, .disable])
        #expect(offered.commands.allSatisfy { $0.isAvailable })
    }

    @Test(
        "Nos outros estados de uma conta que não pode servir, reautenticar não se oferece",
        arguments: [AccountState.unavailable, .error, .unknown, .active])
    func otherStates(state: AccountState) {
        #expect(commands(for: actionAccount(state: state)).commands.map(\.command) == [.disable])
    }

    @Test("Com duas contas do provider no pool, mudar prioridades vem no fim")
    func twoAccounts() {
        let offered = commands(for: actionAccount(state: .tokenExpired), with: [other])

        #expect(offered.commands.map(\.command) == [.reauthenticate, .disable, .changePriorities])
        #expect(offered.commands.allSatisfy { $0.isAvailable })
    }

    @Test("Duas contas Codex no pool também oferecem mudar prioridades")
    func twoCodexAccounts() {
        let codex = actionAccount("c…@example.org", provider: .codex)
        let second = actionAccount("r…@example.org", provider: .codex)

        let offered = commands(for: codex, in: actionListing(.work, [codex, second, actionAccount()]))

        #expect(offered.commands.map(\.command) == [.disable, .changePriorities])
        #expect(offered.commands.allSatisfy { $0.isAvailable })
    }

    @Test("Uma conta desativada com outra do provider no pool oferece reativar e mudar prioridades")
    func disabledWithAnother() {
        let offered = commands(for: actionAccount(state: .disabled), with: [other])

        #expect(offered.commands.map(\.command) == [.enable, .changePriorities])
        #expect(offered.commands.allSatisfy { $0.isAvailable })
    }

    @Test("Uma conta de outro provider não conta para mudar prioridades")
    func otherProvider() {
        let codex = actionAccount("c…@example.org", provider: .codex)

        #expect(commands(for: actionAccount(), with: [codex]).commands.map(\.command) == [.disable])
    }

    @Test("O estado que conta é o que o pool diz agora, não o da linha de onde veio o gesto")
    func freshState() {
        let shown = actionAccount(state: .active)
        let now = actionAccount(state: .disabled)

        let offered = commands(for: shown, in: actionListing(.work, [now]))

        #expect(offered.commands.map(\.command) == [.enable])
        #expect(offered.offered(.disable) == nil)
        #expect(offered.offered(.enable)?.isAvailable == true)
    }
}

@Suite("As razões que valem para o pool inteiro")
struct PoolReasonTests {
    private let account = actionAccount(state: .tokenExpired)

    /// Todos os comandos ficam indisponíveis com essa razão de pool.
    private func expectAll(_ offered: AccountCommands, unavailableBy reason: PoolUnavailability) {
        #expect(offered.poolReason == reason)
        #expect(offered.commands.isEmpty == false)
        #expect(offered.commands.allSatisfy { $0.unavailability == .pool(reason) })
        #expect(offered.commands.allSatisfy { $0.isAvailable == false })
    }

    @Test("Num pool que deixou de responder, a razão é «Work unreachable»")
    func unreachable() {
        let offered = commands(for: account, in: actionListing(.work, [account, other]), as: .unreachable)

        expectAll(offered, unavailableBy: .unreachable)
        #expect(offered.commands.map(\.command) == [.reauthenticate, .disable, .changePriorities])
        #expect(PoolUnavailability.unreachable.text(in: .work) == "Work unreachable")
    }

    @Test("Num pool com uma conta ilegível, a razão é «Work incomplete»")
    func incomplete() {
        let offered = commands(
            for: account, in: actionListing(.work, unreadable: 1, [account, other]), as: .partial)

        expectAll(offered, unavailableBy: .incomplete)
        #expect(PoolUnavailability.incomplete.text(in: .work) == "Work incomplete")
    }

    @Test("Uma conta de estado desconhecido não trava as ações das outras contas do pool")
    func unknownStateDoesNotBlock() {
        let unknown = actionAccount("b…@example.org", state: .unknown)

        let offered = commands(for: account, in: actionListing(.work, [account, unknown]), as: .partial)

        #expect(offered.poolReason == nil)
        #expect(offered.commands.map(\.command) == [.reauthenticate, .disable, .changePriorities])
        #expect(offered.commands.allSatisfy { $0.isAvailable })
    }

    @Test("Uma conta de estado desconhecido conta como conta que não pode servir")
    func unknownStateCannotServe() {
        #expect(AccountState.unknown.canServe == false)
    }

    @Test(
        "Num pool de versão desconhecida, a razão leva o nome do pool no fim",
        arguments: [
            (Pool.personal, "Unknown CLIProxyAPI version in Personal"),
            (.work, "Unknown CLIProxyAPI version in Work"),
            (.studio, "Unknown CLIProxyAPI version in Studio"),
        ])
    func unknownVersion(pool: Pool, text: String) {
        let account = actionAccount(pool: pool, state: .tokenExpired)
        let listing = actionListing(pool, version: nil, [account, actionAccount("b…@example.org", pool: pool)])

        let offered = storeState([pool: stored(listing)]).commands(for: account)

        expectAll(offered, unavailableBy: .unknownVersion)
        #expect(PoolUnavailability.unknownVersion.text(in: pool) == text)
    }

    @Test("A razão da versão desconhecida cede à do pool que deixou de responder")
    func unreachableBeforeUnknownVersion() {
        let offered = commands(
            for: account, in: actionListing(.work, version: nil, [account]), as: .unreachable)

        expectAll(offered, unavailableBy: .unreachable)
    }

    @Test("A razão da versão desconhecida cede à do pool com uma conta ilegível")
    func incompleteBeforeUnknownVersion() {
        let offered = commands(
            for: account, in: actionListing(.work, version: nil, unreadable: 2, [account]), as: .partial)

        expectAll(offered, unavailableBy: .incomplete)
    }

    @Test("Num pool que deixou de responder com uma conta ilegível, a razão é a de não responder")
    func unreachableBeforeIncomplete() {
        let offered = commands(
            for: account, in: actionListing(.work, unreadable: 1, [account]), as: .unreachable)

        expectAll(offered, unavailableBy: .unreachable)
    }

    @Test("Num pool sem acesso, que não mostra contas, os comandos ficam indisponíveis")
    func noAccess() {
        expectAll(commands(for: account, in: nil, as: .noAccess(.keyRejected)), unavailableBy: .noAccess)
    }

    @Test("Num pool de que nenhuma leitura disse nada, os comandos ficam indisponíveis")
    func neverRead() {
        let offered = RefreshState().commands(for: account)

        expectAll(offered, unavailableBy: .notRead)
        #expect(offered.unreadPools == [.personal, .studio])
    }

    @Test("Uma razão de pool diz-se de pool, e uma de conta diz-se de conta")
    func scope() {
        #expect(Unavailability.pool(.unreachable).holdsForWholePool)
        #expect(Unavailability.account(.duplicateAccount).holdsForWholePool == false)
        #expect(Unavailability.account(.requiresVersion(currentVersion)).holdsForWholePool == false)
    }
}

@Suite("As razões que valem só para a conta")
struct AccountReasonTests {
    private func version(_ patch: Int) -> CPAVersion { CPAVersion(major: 8, minor: 0, patch: patch) }

    @Test("Reautenticar uma conta Claude num pool abaixo da 8.0.53 diz a versão mínima")
    func claudeBelowMinimum() {
        let account = actionAccount(state: .tokenExpired)

        let offered = commands(for: account, in: actionListing(.work, version: version(52), [account, other]))

        #expect(offered.poolReason == nil)
        #expect(offered.offered(.reauthenticate)?.unavailability == .account(.requiresVersion(version(53))))
        #expect(offered.offered(.reauthenticate)?.unavailability?.text(in: .work) == "Requires CLIProxyAPI 8.0.53 in Work")
        #expect(offered.offered(.disable)?.isAvailable == true)
        #expect(offered.offered(.changePriorities)?.isAvailable == true)
    }

    @Test("Na 8.0.53, reautenticar uma conta Claude fica disponível")
    func claudeAtMinimum() {
        let account = actionAccount(state: .needsReauthentication)

        let offered = commands(for: account, in: actionListing(.work, version: version(53), [account]))

        #expect(offered.offered(.reauthenticate)?.isAvailable == true)
    }

    @Test("No Codex a mínima é a 8.0.48: entre as duas, só o Claude fica indisponível")
    func perProvider() {
        let claude = actionAccount(state: .tokenExpired)
        let codex = actionAccount("r…@example.org", provider: .codex, state: .tokenExpired)
        let listing = actionListing(.work, version: version(48), [claude, codex])

        #expect(commands(for: claude, in: listing).offered(.reauthenticate)?.isAvailable == false)
        #expect(commands(for: codex, in: listing).offered(.reauthenticate)?.isAvailable == true)
        #expect(Provider.codex.minimumReauthenticationVersion == version(48))
        #expect(Provider.claude.minimumReauthenticationVersion == version(53))
    }

    @Test("A indisponibilidade é por pool: a conta partilhada tem-na num pool e não noutro")
    func perPool() {
        let inWork = actionAccount(pool: .work, state: .tokenExpired, name: "claude-shared")
        let inPersonal = actionAccount(pool: .personal, state: .tokenExpired, name: "claude-shared")
        let state = storeState([
            .work: stored(actionListing(.work, version: version(50), [inWork])),
            .personal: stored(actionListing(.personal, version: version(53), [inPersonal])),
        ])

        #expect(state.commands(for: inWork).offered(.reauthenticate)?.isAvailable == false)
        #expect(state.commands(for: inPersonal).offered(.reauthenticate)?.isAvailable == true)
    }

    @Test(
        "Uma conta cujo `name` aparece repetido no pool fica sem ações, com o nome do pool na razão",
        arguments: [
            (Pool.personal, "Duplicate account in Personal"),
            (.work, "Duplicate account in Work"),
            (.studio, "Duplicate account in Studio"),
        ])
    func duplicateAccount(pool: Pool, text: String) {
        let account = actionAccount(pool: pool, state: .tokenExpired, name: "claude-twice")
        let twin = actionAccount("a…@example.com", pool: pool, state: .active, name: "claude-twice")

        let offered = storeState([pool: stored(actionListing(pool, [account, twin]))]).commands(for: account)

        #expect(offered.poolReason == nil)
        #expect(offered.commands.map(\.command) == [.reauthenticate, .disable, .changePriorities])
        #expect(offered.commands.allSatisfy { $0.unavailability == .account(.duplicateAccount) })
        #expect(offered.commands.allSatisfy { $0.unavailability?.text(in: pool) == text })
    }

    @Test("Uma conta que já não está no pool fica sem ações, por uma razão que não é a da repetida")
    func accountNotFound() {
        let offered = commands(for: actionAccount(), in: actionListing(.work, [other]))

        #expect(offered.poolReason == nil)
        #expect(offered.commands.map(\.command) == [.disable])
        #expect(offered.offered(.disable)?.unavailability == .account(.accountNotFound))
    }

    @Test("A conta que já não está no pool não tem texto de menu: o dela é da janela da ação")
    func accountNotFoundHasNoMenuText() {
        #expect(AccountUnavailability.accountNotFound.text(in: .work) == nil)
    }

    @Test("Mudar prioridades fica indisponível, com a mesma razão, quando a conta repetida é outra do provider")
    func prioritiesWithAnotherDuplicate() {
        let account = actionAccount()
        let twice = actionAccount("b…@example.org", name: "claude-twice")

        let offered = commands(for: account, in: actionListing(.work, [account, twice, twice]))

        #expect(offered.offered(.disable)?.isAvailable == true)
        #expect(offered.offered(.changePriorities)?.unavailability == .account(.duplicateAccount))
        #expect(offered.offered(.changePriorities)?.unavailability?.text(in: .work) == "Duplicate account in Work")
    }

    @Test("Uma conta repetida de outro provider não trava mudar prioridades")
    func duplicateOfAnotherProvider() {
        let account = actionAccount()
        let twice = actionAccount("r…@example.org", provider: .codex, name: "codex-twice")

        let offered = commands(for: account, in: actionListing(.work, [account, other, twice, twice]))

        #expect(offered.commands.map(\.command) == [.disable, .changePriorities])
        #expect(offered.commands.allSatisfy { $0.isAvailable })
    }

    @Test("A razão do pool vem antes da razão da conta")
    func poolBeforeAccount() {
        let account = actionAccount(state: .tokenExpired)

        let offered = commands(
            for: account, in: actionListing(.work, version: version(50), unreadable: 1, [account]), as: .partial)

        #expect(offered.offered(.reauthenticate)?.unavailability == .pool(.incomplete))
    }
}

@Suite("Os pools que ficaram por ler")
struct UnreadPoolsTests {
    private let account = actionAccount()

    @Test("Com os três pools lidos, nenhum ficou por ler")
    func allRead() {
        #expect(commands(for: account).unreadPools.isEmpty)
    }

    @Test("Um pool que não foi lido não trava as ações noutro pool, e a regra diz qual")
    func otherPoolUnread() {
        let state = storeState([
            .work: stored(actionListing(.work, [account])),
            .studio: stored(actionListing(.studio, []), as: .unreachable),
            .personal: stored(nil, as: .noAccess(.noKey)),
        ])

        let offered = state.commands(for: account)

        #expect(offered.offered(.disable)?.isAvailable == true)
        #expect(offered.unreadPools == [.personal, .studio])
    }

    @Test("Um pool que respondeu em parte foi lido")
    func partialIsRead() {
        let state = storeState([
            .work: stored(actionListing(.work, [account])),
            .personal: stored(actionListing(.personal, unreadable: 1, []), as: .partial),
        ])

        #expect(state.commands(for: account).unreadPools.isEmpty)
    }
}

@Suite("Os comandos a partir de uma consulta")
struct RefreshCommandsTests {
    private let account = actionAccount(state: .tokenExpired)

    private func refresh(_ attempts: [Pool: PoolReadAttempt]) -> Refresh {
        Refresh(attempts: attempts, failure: .noConnection)
    }

    @Test("A consulta de uma ação diz os mesmos comandos que a loja")
    func sameAnswer() {
        let refresh = refresh([
            .work: .read(actionListing(.work, [account, other])),
            .personal: .read(actionListing(.personal, [])),
            .studio: .failed(.timedOut),
        ])

        let offered = refresh.commands(for: account)

        #expect(offered.commands.map(\.command) == [.reauthenticate, .disable, .changePriorities])
        #expect(offered.commands.allSatisfy { $0.isAvailable })
        #expect(offered.unreadPools == [.studio])
    }

    @Test("Se o pool alvo deixou de responder nessa consulta, os comandos ficam indisponíveis")
    func targetUnreachable() {
        let refresh = refresh([
            .work: .failed(.noConnection),
            .personal: .read(actionListing(.personal, [])),
            .studio: .read(actionListing(.studio, [])),
        ])

        let offered = refresh.commands(for: account)

        #expect(offered.poolReason == .unreachable)
        #expect(offered.commands.map(\.command) == [.reauthenticate, .disable])
        #expect(offered.commands.allSatisfy { $0.isAvailable == false })
    }

    @Test("Numa consulta falhada nenhum pool foi lido")
    func failedRefresh() {
        let offered = refresh([.work: .failed(.timedOut)]).commands(for: account)

        #expect(offered.poolReason == .notRead)
        #expect(offered.unreadPools == [.personal, .studio])
    }
}
