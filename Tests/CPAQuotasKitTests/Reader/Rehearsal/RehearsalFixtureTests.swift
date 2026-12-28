import Foundation
import Testing

@testable import CPAQuotasKit

// A fixture de que o servidor de gestão falso arranca (`rehearsal.json`), lida
// como o `--fixture` a lê: tem de deixar provocar os sete pontos do ensaio
// (ADR 0016), com as três ações disponíveis nos dois providers.

@Suite("O ensaio: a fixture do servidor de gestão falso")
struct RehearsalFixtureTests {
    private static let now = Date(timeIntervalSince1970: 1_797_443_880)

    /// Os comandos disponíveis de cada conta, pelo `name`, depois de uma consulta à fixture.
    private func availableCommands() async throws -> [String: Set<AccountCommand>] {
        let file = try #require(
            Bundle.module.url(forResource: "rehearsal", withExtension: "json", subdirectory: "Fixtures"),
            "Falta a fixture rehearsal.json")
        let reader = ManagementReader(
            transport: FixtureTransport(file: file, now: { Self.now }), keychain: FixtureKeychain(file: file))
        let refresh = await reader.refresh(at: Self.now)
        var commands: [String: Set<AccountCommand>] = [:]
        for pool in Pool.allCases {
            let read = try #require(refresh.reads[pool])
            #expect(read.status == .read, "\(pool.name) não foi lido por inteiro")
            for account in read.listing?.accounts ?? [] {
                let offered = refresh.commands(for: account).commands.filter(\.isAvailable).map(\.command)
                commands[account.credentialName.value] = Set(offered)
            }
        }
        return commands
    }

    @Test("os três pools leem-se por inteiro, numa versão que deixa reautenticar nos dois providers")
    func everyPoolIsReadInAVersionThatAllowsReauthenticating() async throws {
        let file = try #require(
            Bundle.module.url(forResource: "rehearsal", withExtension: "json", subdirectory: "Fixtures"))
        let reader = ManagementReader(
            transport: FixtureTransport(file: file, now: { Self.now }), keychain: FixtureKeychain(file: file))
        let refresh = await reader.refresh(at: Self.now)

        for pool in Pool.allCases {
            let version = try #require(refresh.reads[pool]?.listing?.version, "\(pool.name) sem versão")
            #expect(version >= Provider.claude.minimumReauthenticationVersion)
            #expect(version >= Provider.codex.minimumReauthenticationVersion)
        }
    }

    @Test("desativar, reativar e mudar prioridades ficam disponíveis")
    func disableEnableAndPrioritiesAreAvailable() async throws {
        let commands = try await availableCommands()

        #expect(commands["claude-ana@example.com"] == [.disable, .changePriorities])
        #expect(commands["claude-helena@example.com"] == [.enable, .changePriorities])
        #expect(commands["codex-plus-eva@example.com"] == [.disable, .changePriorities])
    }

    @Test("há contas a reautenticar nos dois providers, que chegam para o ponto 3 e para o ponto 7")
    func thereAreAccountsToReauthenticateForPointsThreeAndSeven() async throws {
        let commands = try await availableCommands()

        // O ponto 3, até ao fim, num de cada provider.
        #expect(commands["claude-duarte@example.com"]?.contains(.reauthenticate) == true)
        #expect(commands["codex-plus-filipe@example.org"]?.contains(.reauthenticate) == true)
        // O ponto 7, a recusa de identidade, sem depender das do ponto 3.
        #expect(commands["codex-plus-nuno@example.org"]?.contains(.reauthenticate) == true)
        #expect(commands["claude-olga@example.com"]?.contains(.reauthenticate) == true)
    }

    @Test("o id de cada conta não é o seu name: a confirmação do alvo compara o id")
    func eachAccountsIdIsNotItsName() async throws {
        let file = try #require(
            Bundle.module.url(forResource: "rehearsal", withExtension: "json", subdirectory: "Fixtures"))
        let reader = ManagementReader(
            transport: FixtureTransport(file: file, now: { Self.now }), keychain: FixtureKeychain(file: file))
        let refresh = await reader.refresh(at: Self.now)

        let accounts = Pool.allCases.flatMap { refresh.reads[$0]?.listing?.accounts ?? [] }
        #expect(accounts.count == 14)
        #expect(accounts.allSatisfy { $0.id.value != $0.credentialName.value })
    }
}
