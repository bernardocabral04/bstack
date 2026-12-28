import Foundation
import Testing

@testable import CPAQuotasKit

// Mudar prioridades do gesto ao resultado, pelo condutor e pelo caminho comum,
// com o falso da API de gestão no lugar do transporte. Nenhum teste toca na
// rede, no Keychain nem na pasta da app; as contas são fictícias.

private let fieldsPath = "/v8/management/credentials/fields"

/// O condutor com o lugar de mudar prioridades, sobre o falso da API de gestão.
@MainActor
private struct PrioritiesBench {
    let api: ManagementAPIFake
    let clock: FakeClock
    let store: StateStore
    let log: FakeChangeLog
    let driver: ActionDriver
    private let initial: [Pool: [FakeCredential]]

    /// O Personal tem duas contas Claude, a Ana preferida, e uma Codex.
    static let pools: [Pool: [FakeCredential]] = [
        .personal: [
            FakeCredential("ana@example.com", priority: 2),
            FakeCredential("mia@example.org", priority: 1),
            FakeCredential("carla@example.com", provider: "codex", priority: nil),
        ],
        .work: [FakeCredential("walter@example.com", priority: 2), FakeCredential("dora@example.org", priority: 1)],
        .studio: [FakeCredential("kim@example.org")],
    ]

    init(_ pools: [Pool: [FakeCredential]] = PrioritiesBench.pools) {
        api = ManagementAPIFake(pools)
        initial = pools
        clock = FakeClock()
        let reader = ManagementReader(transport: api, keychain: FakeKeychain())
        store = StateStore(reader: reader, clock: clock)
        log = FakeChangeLog()
        driver = ActionDriver(
            store: store,
            seams: ActionSeams(reader: reader, clock: clock, changeLog: log, listener: nil),
            slots: ActionSlots(priorities: PrioritiesSlot()))
    }

    /// A conta com o endereço dado, como a primeira leitura a daria.
    func account(_ email: String = "ana@example.com", in pool: Pool = .personal) async throws -> Account {
        let attempt = await ManagementReader(transport: ManagementAPIFake(initial), keychain: FakeKeychain())
            .read(pool, at: clock.now)
        return try #require(attempt.listing?.accounts.first { $0.credentialName.value.hasSuffix(email) })
    }

    /// Espera pela lista das prioridades na janela: a primeira, ou a que vem
    /// depois de `previous`.
    func list(after previous: PrioritiesList? = nil, sourceLocation: SourceLocation = #_sourceLocation) async
        -> PrioritiesList?
    {
        var shown: PrioritiesList?
        await eventually("a lista das prioridades aparece", sourceLocation: sourceLocation) {
            if case .slot(.changePriorities, let model) = driver.phase, let list = model as? PrioritiesList,
                list !== previous
            {
                shown = list
            }
            return shown != nil
        }
        return shown
    }

    func end(sourceLocation: SourceLocation = #_sourceLocation) async {
        await eventually("a ação acaba", sourceLocation: sourceLocation) {
            switch driver.phase {
            case .result, .stopped: true
            default: false
            }
        }
    }

    var result: ActionResult? {
        if case .result(let result) = driver.phase { result } else { nil }
    }

    /// As escritas que o pool recebeu, como `name` e `priority`.
    var priorityWrites: [[String: AnyHashable]] {
        api.actionRequests.map { $0.fields ?? [:] }
    }

    /// As contas Claude do Personal pela ordem em que o painel as mostra.
    var panelOrder: [String] {
        let personal = store.state.shownPools(at: clock.now).first { $0.pool == .personal }
        return personal?.providers.first { $0.provider == .claude }?.accounts.map(\.account.maskedAddress) ?? []
    }
}

@MainActor
@Suite("Mudar prioridades")
struct ChangePrioritiesTests {
    @Test("O lugar conduz «Change Priorities…», e a app passa a oferecê-lo")
    func theSlotDrivesTheCommand() {
        #expect(PrioritiesSlot().commands == [.changePriorities])
        #expect(ActionSlots().commands.contains(.changePriorities))
    }

    @Test("Depois da leitura, a janela mostra a lista das prioridades do provider nesse pool")
    func theWindowShowsTheList() async throws {
        let bench = PrioritiesBench()

        #expect(bench.driver.start(.changePriorities, on: try await bench.account("mia@example.org")))
        let list = try #require(await bench.list())

        #expect(list.provider == .claude)
        #expect(list.pool == .personal)
        #expect(list.accounts.map(\.maskedAddress) == ["a…@example.com", "m…@example.org"])
        #expect(list.joints == [.then])
        #expect(!list.canChange)
        // Só a leitura dos três pools: a lista não escreve nada.
        #expect(bench.api.actionRequests.isEmpty)
    }

    @Test("Uma troca simples: escreve só `name` e `priority`, primeiro a que sobe, e o resultado diz a ordem")
    func aSimpleSwap() async throws {
        let bench = PrioritiesBench()
        bench.driver.start(.changePriorities, on: try await bench.account())
        let list = try #require(await bench.list())

        list.moveUp(1)
        list.change()
        await bench.end()

        #expect(bench.api.actionRequests.allSatisfy { $0.method == .patch && $0.path == fieldsPath })
        #expect(bench.api.actionRequests.allSatisfy { $0.pool == .personal })
        #expect(
            bench.priorityWrites == [
                ["name": "claude-mia@example.org", "priority": 2], ["name": "claude-ana@example.com", "priority": 1],
            ])
        #expect(bench.api.credential("mia@example.org", in: .personal)?.priority == 2)
        #expect(bench.api.credential("ana@example.com", in: .personal)?.priority == 1)
        #expect(bench.api.credential("mia@example.org", in: .personal)?.extraFields.isEmpty == true)

        let result = try #require(bench.result)
        #expect(result.mark == .done)
        #expect(result.title == "Changed Claude priorities in Personal")
        #expect(
            result.body
                == "Verified: the order in Personal is now m…@example.org, then a…@example.com. Work and Studio did not change. Sessions in progress stay on the account they are on."
        )
        #expect(!result.offersTryAgain)
        #expect(bench.log.intents.first?.action == .changePriorities)
        #expect(bench.log.outcomes == [.done])
    }

    @Test("Depois de a ação acabar, o painel mostra as contas pela nova ordem")
    func thePanelShowsTheNewOrder() async throws {
        let bench = PrioritiesBench()
        bench.driver.start(.changePriorities, on: try await bench.account())
        let list = try #require(await bench.list())
        #expect(bench.panelOrder == ["a…@example.com", "m…@example.org"])

        list.moveDown(0)
        list.change()
        await bench.end()

        #expect(bench.panelOrder == ["m…@example.org", "a…@example.com"])
    }

    @Test("Uma ordem com contas que alternam: só se escrevem as contas cujo número muda")
    func anOrderWithAlternatingAccounts() async throws {
        let bench = PrioritiesBench([
            .personal: [
                FakeCredential("ana@example.com", priority: 3),
                FakeCredential("bea@example.org", priority: 2),
                FakeCredential("mia@example.org", priority: 1),
            ],
            .work: [FakeCredential("walter@example.com")],
            .studio: [FakeCredential("kim@example.org")],
        ])
        bench.driver.start(.changePriorities, on: try await bench.account())
        let list = try #require(await bench.list())

        // A Bea passa a alternar com a Ana; a Mia fica no degrau seguinte.
        list.toggleJoint(0)
        list.change()
        await bench.end()

        #expect(
            bench.priorityWrites == [
                ["name": "claude-bea@example.org", "priority": 3], ["name": "claude-mia@example.org", "priority": 2],
            ])
        let result = try #require(bench.result)
        #expect(result.mark == .done)
        #expect(
            result.body
                == "Verified: the order in Personal is now a…@example.com and b…@example.org alternating, then m…@example.org. Work and Studio did not change. Sessions in progress stay on the account they are on."
        )
    }

    @Test("Se um pedido falhar a meio, repõem-se as contas já alteradas, e o resultado di-lo")
    func aFailureMidwayRestoresTheChangedAccounts() async throws {
        let bench = PrioritiesBench()
        // A segunda escrita, a da Ana, é recusada.
        bench.api.before({ $0.fields?["name"] == AnyHashable("claude-ana@example.com") }) { $0.nextWrites(.refuse(status: 500)) }
        bench.driver.start(.changePriorities, on: try await bench.account())
        let list = try #require(await bench.list())

        list.moveUp(1)
        list.change()
        await bench.end()

        #expect(
            bench.priorityWrites == [
                ["name": "claude-mia@example.org", "priority": 2], ["name": "claude-ana@example.com", "priority": 1],
                // A reposição: só a Mia, a que já tinha mudado.
                ["name": "claude-mia@example.org", "priority": 1],
            ])
        #expect(bench.api.credential("mia@example.org", in: .personal)?.priority == 1)
        #expect(bench.api.credential("ana@example.com", in: .personal)?.priority == 2)

        let result = try #require(bench.result)
        #expect(result.mark == .notDone)
        #expect(result.title == "Could not change Claude priorities in Personal")
        #expect(
            result.body == "Personal did not confirm the change. The previous state was restored and verified. Nothing changed.")
        #expect(bench.log.outcomes == [.restored])
        #expect(bench.panelOrder == ["a…@example.com", "m…@example.org"])
    }

    @Test("«Cancel» fecha a janela sem escrever nada")
    func cancelWritesNothing() async throws {
        let bench = PrioritiesBench()
        bench.driver.start(.changePriorities, on: try await bench.account())
        let list = try #require(await bench.list())
        list.moveUp(1)

        bench.driver.close()
        await eventually("a janela fecha") { bench.driver.phase == nil }

        #expect(bench.api.actionRequests.isEmpty)
        #expect(bench.log.intents.isEmpty)
    }

    @Test("Se a leitura do gesto mostra o provider com uma só conta, a janela di-lo e nada se escreve")
    func onlyOneAccountLeftAtTheGesture() async throws {
        let bench = PrioritiesBench()
        let account = try await bench.account()
        // Entre o painel e o gesto, a Mia saiu do Personal.
        bench.api.remove("mia@example.org", from: .personal)

        bench.driver.start(.changePriorities, on: account)
        await bench.end()

        let result = try #require(bench.result)
        #expect(result.mark == .notDone)
        #expect(result.title == "Nothing to reorder")
        #expect(result.body == "Claude has only one account in Personal now. Nothing changed.")
        #expect(!result.offersTryAgain)
        #expect(bench.api.actionRequests.isEmpty)
        #expect(bench.log.intents.isEmpty)
    }

    @Test("«Change Priorities» aplica logo, sem confirmação à parte: os passos têm o título da lista")
    func changeAppliesWithoutAConfirmation() async throws {
        let bench = PrioritiesBench()
        bench.driver.start(.changePriorities, on: try await bench.account())
        let list = try #require(await bench.list())
        // A verificação fica a meio: antes de escrever só se lê o Personal.
        bench.api.hold { $0.isListing && $0.pool == .work }

        list.moveUp(1)
        list.change()
        var seen: ActionSteps?
        await eventually("os passos chegam à verificação") {
            guard case .steps(let steps) = bench.driver.phase, steps.steps.last?.kind == .verifying else { return false }
            seen = steps
            return true
        }
        bench.api.release()
        await bench.end()

        let steps = try #require(seen)
        #expect(steps.title == "Change Claude priorities in Personal")
        #expect(
            steps.steps.map(\.kind) == [
                .targetUnchanged(.personal, since: .prioritiesList), .writing("Changing priorities…"), .verifying,
            ])
        #expect(ActionWording.step(steps.steps[0].kind) == "Personal unchanged since you chose the order")
    }

    @Test("Uma mudança na conta Codex do pool não trava a mudança das prioridades Claude")
    func anotherProviderDoesNotRefuse() async throws {
        let bench = PrioritiesBench()
        bench.driver.start(.changePriorities, on: try await bench.account())
        let list = try #require(await bench.list())
        // Entre a lista e a leitura de antes de escrever, alguém desativa a Codex.
        bench.api.before({ $0.isListing && $0.pool == .personal }) { api in
            api.change("carla@example.com", in: .personal) { $0.disabled = true }
        }

        list.moveUp(1)
        list.change()
        await bench.end()

        #expect(
            bench.priorityWrites == [
                ["name": "claude-mia@example.org", "priority": 2], ["name": "claude-ana@example.com", "priority": 1],
            ])
        // A verificação conta a mudança da Codex como estava antes de escrever.
        let result = try #require(bench.result)
        #expect(result.mark == .done)
        #expect(result.body.contains("Work and Studio did not change."))
        #expect(bench.api.credential("carla@example.com", in: .personal)?.disabled == true)
        #expect(bench.log.outcomes == [.done])
    }

    @Test("A recusa de mudar prioridades fala na ordem escolhida, não numa confirmação")
    func theRefusalSpeaksOfTheChosenOrder() async throws {
        let bench = PrioritiesBench()
        bench.driver.start(.changePriorities, on: try await bench.account())
        let list = try #require(await bench.list())
        bench.api.before({ $0.isListing && $0.pool == .personal }) { api in
            api.change("mia@example.org", in: .personal) { $0.priority = 5 }
        }

        list.moveUp(1)
        list.change()
        await eventually("a recusa aparece") {
            if case .changed = bench.driver.phase { true } else { false }
        }

        guard case .changed(let changed) = bench.driver.phase else { return }
        #expect(changed.since == .prioritiesList)
        #expect(ActionWording.changedTitle(of: changed) == "Personal changed since you chose the order")
        #expect(
            ActionWording.changedClosing(of: changed)
                == "Nothing was written. Review the new state and choose again.")
    }

    @Test("Se o pool mudou desde a lista, «Review» volta à lista com a ordem nova, sem nada escrito")
    func reviewShowsTheListAgain() async throws {
        let bench = PrioritiesBench()
        bench.driver.start(.changePriorities, on: try await bench.account())
        let list = try #require(await bench.list())
        // Outra pessoa põe a Mia à frente antes da leitura de antes de escrever.
        bench.api.before({ $0.isListing && $0.pool == .personal }) { api in
            api.change("mia@example.org", in: .personal) { $0.priority = 5 }
        }

        list.moveUp(1)
        list.change()
        await eventually("a recusa aparece") {
            if case .changed = bench.driver.phase { true } else { false }
        }
        #expect(bench.api.actionRequests.isEmpty)
        bench.driver.review()

        let again = try #require(await bench.list(after: list))
        #expect(again.accounts.map(\.maskedAddress) == ["m…@example.org", "a…@example.com"])
        #expect(!again.canChange)
    }

    // MARK: - A mudança não confirmada (ask 29)

    /// O Personal com uma terceira conta Claude, a Lia, que a mudança não mexe.
    private static let withLia: [Pool: [FakeCredential]] = {
        var pools = PrioritiesBench.pools
        pools[.personal]?.append(FakeCredential("lia@example.org", priority: 0))
        return pools
    }()

    /// Põe a Mia à frente da Ana, e espera pelo resultado.
    private func moveMiaUp(_ bench: PrioritiesBench) async throws -> ActionResult {
        bench.driver.start(.changePriorities, on: try await bench.account())
        let list = try #require(await bench.list())
        list.moveUp(1)
        list.change()
        await bench.end()
        return try #require(bench.result)
    }

    @Test("Uma escrita recusada com outra conta do provider mudada diz essa conta, e não «Nothing changed.»")
    func refusedWithAnotherAccountChanged() async throws {
        let bench = PrioritiesBench(Self.withLia)
        bench.api.nextWrites(.refuse(status: 500))
        bench.api.before({ $0.method == .patch }) { $0.change("lia@example.org", in: .personal) { $0.disabled = true } }

        let result = try await moveMiaUp(bench)

        #expect(bench.priorityWrites.count == 1)
        #expect(result.mark == .notDone)
        #expect(result.title == "Could not change Claude priorities in Personal")
        #expect(result.body == "Personal did not confirm the change. Claude · l…@example.org changed during the action.")
        #expect(bench.log.outcomes == [.notApplied])
    }

    @Test("Uma conta da mudança que nunca foi escrita, mudada por outra mão, também se diz")
    func aPlannedAccountNeverWrittenIsNamed() async throws {
        let bench = PrioritiesBench()
        // A primeira escrita, a da Mia, é recusada: a da Ana não sai, e alguém
        // desativa a Ana entretanto.
        bench.api.nextWrites(.refuse(status: 500))
        bench.api.before({ $0.method == .patch }) { $0.change("ana@example.com", in: .personal) { $0.disabled = true } }

        let result = try await moveMiaUp(bench)

        #expect(bench.priorityWrites == [["name": "claude-mia@example.org", "priority": 2]])
        #expect(result.body == "Personal did not confirm the change. Claude · a…@example.com changed during the action.")
        #expect(bench.log.outcomes == [.notApplied])
    }

    @Test("Uma mudança reposta com outra conta do provider mudada diz essa conta, e não «Nothing changed.»")
    func restoredWithAnotherAccountChanged() async throws {
        let bench = PrioritiesBench(Self.withLia)
        bench.api.before({ $0.method == .patch }) { $0.change("lia@example.org", in: .personal) { $0.disabled = true } }

        let result = try await moveMiaUp(bench)

        #expect(bench.api.credential("ana@example.com", in: .personal)?.priority == 2)
        #expect(bench.api.credential("mia@example.org", in: .personal)?.priority == 1)
        #expect(result.mark == .notDone)
        #expect(result.title == "Could not change Claude priorities in Personal")
        #expect(
            result.body
                == "Personal did not confirm the change. The previous state was restored and verified. Claude · l…@example.org changed during the action."
        )
        #expect(bench.log.outcomes == [.restored])
    }

    @Test("A reposição escrita com o pool alvo por ler depois dela diz que não se verificou")
    func restoreWrittenAndTargetNotReadAfter() async throws {
        let bench = PrioritiesBench(Self.withLia)
        // A mudança é aplicada e a Lia muda; depois da verificação, a app repõe,
        // e o Personal não responde à leitura que se segue à reposição.
        bench.api.before({ $0.method == .patch }) { api in
            api.change("lia@example.org", in: .personal) { $0.disabled = true }
            api.before({ $0.isListing && $0.pool == .personal }) { api in
                api.before({ $0.method == .patch }) { api in
                    api.before({ $0.isListing && $0.pool == .personal }) { $0.setUnreachable(.personal) }
                }
            }
        }

        let result = try await moveMiaUp(bench)

        #expect(result.mark == .notDone)
        #expect(result.title == "Could not verify Claude priorities in Personal")
        #expect(
            result.body
                == "Personal did not confirm the change. The previous state was written back, and Personal did not answer afterwards: not verified."
        )
        #expect(bench.log.outcomes == [.notVerified])
    }
}
