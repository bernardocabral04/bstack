import Foundation
import Testing

@testable import CPAQuotasKit

// O que o caminho comum faz e diz quando não sabe o que ficou no pool alvo
// (ADR 0021): repõe só o campo que ainda tem o valor pedido, não repõe nada sem
// ler o pool alvo depois da escrita, e só diz «Nothing changed.» quando é um
// facto. Com o falso da API de gestão e o registo falso.

@MainActor
@Suite("O caminho comum quando não sabe o que ficou no pool")
struct UnknownPoolStateTests {
    private static let twoPriorities: @MainActor (ActionRun) -> [RequestedChange] = { _ in
        [
            RequestedChange(CredentialName("claude-dora@example.org"), priority: 2),
            RequestedChange(CredentialName("claude-walter@example.com"), priority: 1),
        ]
    }

    /// A primeira leitura do Work depois da primeira escrita: a da verificação.
    private static func atTheVerification(_ bench: DriverBench, _ run: @escaping @Sendable (ManagementAPIFake) -> Void) {
        bench.api.before({ $0.method == .patch }) { api in
            api.before({ $0.isListing && $0.pool == .work }, run)
        }
    }

    // MARK: - Repor só o que a ação pode ter deixado

    @Test("Uma conta que outra mão mudou durante a ação fica como está; a outra conta da ação repõe-se")
    func aFieldWithAnotherValueIsLeftAsIs() async throws {
        let bench = DriverBench()
        bench.slot.action = .changePriorities
        bench.slot.changes = Self.twoPriorities
        // As duas escritas são aplicadas; antes da verificação, alguém põe o Walter a 8.
        bench.api.before({ $0.fields?["name"] == AnyHashable("claude-walter@example.com") }) { api in
            api.before({ $0.isListing && $0.pool == .work }) { $0.change("walter@example.com", in: .work) { $0.priority = 8 } }
        }

        try await bench.runToTheEnd(.changePriorities)

        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.kind == .leftAsIs)
        #expect(outcome.leftAsIs.map(\.maskedAddress) == ["w…@example.com"])
        #expect(outcome.leftAsIs.first?.priority == 8)
        // A Dora tem o valor pedido: repõe-se. O Walter tem outro: nenhuma escrita.
        #expect(
            bench.api.actionRequests.dropFirst(2).map(\.fields) == [["name": "claude-dora@example.org", "priority": 1]])
        #expect(bench.api.credential("walter@example.com", in: .work)?.priority == 8)
        #expect(bench.api.credential("dora@example.org", in: .work)?.priority == 1)
        #expect(bench.log.outcomes == [.notApplied])
    }

    @Test("Uma escrita sem resposta numa conta que outra mão mudou também fica como está")
    func aFieldWithAnotherValueAfterAWriteWithoutAnAnswer() async throws {
        let bench = DriverBench()
        bench.slot.action = .changePriorities
        bench.slot.changes = { _ in [RequestedChange(CredentialName("claude-walter@example.com"), priority: 3)] }
        bench.api.nextWrites(.dropWithoutAnswer)
        Self.atTheVerification(bench) { $0.change("walter@example.com", in: .work) { $0.priority = 8 } }

        try await bench.runToTheEnd(.changePriorities)

        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.kind == .leftAsIs)
        #expect(bench.api.actionRequests.count == 1)
        #expect(bench.api.credential("walter@example.com", in: .work)?.priority == 8)
    }

    @Test("Outra mão que põe exatamente o valor pedido não se distingue da escrita: repõe-se")
    func theSameValueAsRequestedIsRestored() async throws {
        let bench = DriverBench()
        // O Work aceita sem aplicar, mas alguém desativa o Walter na mesma hora,
        // e o Personal muda: a ação não se confirma.
        bench.api.nextWrites(.acceptWithoutApplying)
        bench.api.before({ $0.method == .patch }) { api in
            api.change("walter@example.com", in: .work) { $0.disabled = true }
            api.change("ana@example.com", in: .personal) { $0.disabled = true }
        }

        try await bench.runToTheEnd()

        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.kind == .restored)
        #expect(
            bench.api.actionRequests.map(\.fields) == [
                ["name": "claude-walter@example.com", "disabled": true],
                ["name": "claude-walter@example.com", "disabled": false],
            ])
        #expect(bench.api.credential("walter@example.com", in: .work)?.disabled == false)
        #expect(bench.log.outcomes == [.restored])
    }

    @Test("Uma conta reposta que outra mão muda durante a reposição não se dá por reposta e verificada")
    func aRestoredAccountChangedDuringTheRestoreIsNotBack() async throws {
        let bench = DriverBench()
        bench.slot.action = .changePriorities
        bench.slot.changes = { _ in [RequestedChange(CredentialName("claude-walter@example.com"), priority: 3)] }
        // A escrita é aplicada, o Personal muda, e durante a reposição alguém
        // põe o Walter a 8.
        bench.api.before({ $0.method == .patch }) { api in
            api.change("ana@example.com", in: .personal) { $0.disabled = true }
            api.before({ $0.method == .patch }) { api in
                api.before({ $0.isListing && $0.pool == .work }) {
                    $0.change("walter@example.com", in: .work) { $0.priority = 8 }
                }
            }
        }

        try await bench.runToTheEnd(.changePriorities)

        #expect(bench.slot.outcomes.first?.kind == .notRestored)
        #expect(bench.api.actionRequests.count == 2)
        #expect(bench.api.credential("walter@example.com", in: .work)?.priority == 8)
    }

    // MARK: - O pool alvo por ler depois da escrita

    @Test("Com o pool alvo por ler depois de uma escrita aceite, a app não repõe nada e diz que não verificou")
    func theTargetIsNotReadAfterAnAcceptedWrite() async throws {
        let bench = DriverBench()
        Self.atTheVerification(bench) { $0.setUnreachable(.work) }

        try await bench.runToTheEnd()

        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.kind == .notVerified)
        #expect(!outcome.hadUnansweredWrite)
        // Só a escrita da ação: nenhuma reposição às cegas.
        #expect(bench.api.actionRequests.map(\.fields) == [["name": "claude-walter@example.com", "disabled": true]])
        #expect(bench.api.credential("walter@example.com", in: .work)?.disabled == true)
        // Depois da verificação não sai mais nenhum pedido: a app para.
        #expect(bench.api.requests.last?.isListing == true)
        #expect(bench.log.outcomes == [.notVerified])
    }

    @Test("Uma reposição enviada sem resposta, com o pool alvo por ler depois dela, também não se verificou")
    func aRestoreWithoutAnAnswerAndTheTargetNotReadAfter() async throws {
        let bench = DriverBench()
        // A escrita é aplicada e a Dora muda: a app repõe o Walter, a reposição
        // fica sem resposta, e o Work não responde à leitura seguinte.
        bench.api.before({ $0.method == .patch }) { api in
            api.change("dora@example.org", in: .work) { $0.priority = 5 }
            api.before({ $0.method == .patch }) { api in
                api.nextWrites(.applyWithoutAnswer)
                api.before({ $0.isListing && $0.pool == .work }) { $0.setUnreachable(.work) }
            }
        }

        try await bench.runToTheEnd()

        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.kind == .notVerified)
        #expect(outcome.wasWrittenBack)
        #expect(bench.api.actionRequests.count == 2)
        #expect(bench.log.outcomes == [.notVerified])
    }

    @Test("Com a escrita também sem resposta, a app não repõe nada e sabe que o pool não respondeu à escrita")
    func theTargetIsNotReadAfterAWriteWithoutAnAnswer() async throws {
        let bench = DriverBench()
        bench.api.nextWrites(.applyWithoutAnswer)
        Self.atTheVerification(bench) { $0.setUnreachable(.work) }

        try await bench.runToTheEnd()

        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.kind == .notVerified)
        #expect(outcome.hadUnansweredWrite)
        #expect(bench.api.actionRequests.count == 1)
        #expect(bench.log.outcomes == [.notVerified])
    }

    @Test("Numa mudança de prioridades com o pool alvo por ler depois, nenhuma conta se repõe")
    func prioritiesWithTheTargetNotReadAfterwards() async throws {
        let bench = DriverBench()
        bench.slot.action = .changePriorities
        bench.slot.changes = Self.twoPriorities
        bench.api.before({ $0.fields?["name"] == AnyHashable("claude-walter@example.com") }) { api in
            api.before({ $0.isListing && $0.pool == .work }) { $0.setUnreachable(.work) }
        }

        try await bench.runToTheEnd(.changePriorities)

        #expect(bench.slot.outcomes.first?.kind == .notVerified)
        #expect(bench.api.actionRequests.count == 2)
        #expect(bench.log.outcomes == [.notVerified])
    }

    @Test("Com o pool alvo sem acesso depois da escrita, também não verificou, e nada se repõe")
    func theTargetWithoutAccessAfterTheWrite() async throws {
        let bench = DriverBench()
        bench.api.before({ $0.method == .patch }) { [keychain = bench.keychain] _ in
            keychain.store("wrong-fake-key", for: .work)
        }

        try await bench.runToTheEnd()

        #expect(bench.slot.outcomes.first?.kind == .notVerified)
        #expect(bench.api.actionRequests.count == 1)
        #expect(bench.log.outcomes == [.notVerified])
    }

    // MARK: - Uma escrita recusada, com o pool alvo por ler depois (ask 37)

    @Test("Desativar com a escrita recusada e o pool alvo por ler depois: diz que o pool recusou e que nada mudou")
    func disablingRefusedWithTheTargetNotReadAfter() async throws {
        let bench = DriverBench()
        bench.api.nextWrites(.refuse(status: 409))
        Self.atTheVerification(bench) { $0.setUnreachable(.work) }

        try await bench.runToTheEnd()

        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.kind == .notApplied)
        #expect(outcome.hadRefusedWrite)
        #expect(outcome.targetNotReadAfter)
        #expect(outcome.action == .disable)
        let result = DisableWording.result(of: .disable, on: try await bench.account(), outcome)
        #expect(result.title == "Could not disable Claude · w…@example.com in Work")
        #expect(result.body == "Work refused the change and did not answer afterwards. Nothing changed.")
        #expect(bench.api.actionRequests.count == 1)
        #expect(bench.log.outcomes == [.notApplied])
    }

    @Test("Reativar com a escrita recusada e o pool alvo por ler depois: o mesmo texto")
    func enablingRefusedWithTheTargetNotReadAfter() async throws {
        var pools = DriverBench.pools
        pools[.work]![0].disabled = true
        let bench = DriverBench(pools)
        bench.slot.action = .enable
        bench.slot.changes = { run in [RequestedChange(run.account.credentialName, disabled: false)] }
        bench.api.nextWrites(.refuse(status: 409))
        Self.atTheVerification(bench) { $0.setUnreachable(.work) }

        try await bench.runToTheEnd(.enable)

        let outcome = try #require(bench.slot.outcomes.first)
        let result = DisableWording.result(of: .enable, on: try await bench.account(), outcome)
        #expect(result.title == "Could not enable Claude · w…@example.com in Work")
        #expect(result.body == "Work refused the change and did not answer afterwards. Nothing changed.")
    }

    @Test("Com a escrita recusada e o pool alvo lido depois, fica «did not confirm the change»")
    func refusedWithTheTargetReadAfter() async throws {
        let bench = DriverBench()
        bench.api.nextWrites(.refuse(status: 409))

        try await bench.runToTheEnd()

        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.hadRefusedWrite)
        #expect(!outcome.targetNotReadAfter)
        #expect(ActionWording.notConfirmed(outcome, in: .work) == "Work did not confirm the change. Nothing changed.")
    }

    @Test("Mudar prioridades com uma escrita aceite, outra recusada e o pool alvo por ler depois: aceite só em parte")
    func prioritiesAcceptedOnlyInPartWithTheTargetNotReadAfter() async throws {
        let bench = DriverBench()
        bench.slot.action = .changePriorities
        bench.slot.changes = Self.twoPriorities
        // A da Dora é aplicada; a do Walter é recusada, e o Work não responde à verificação.
        bench.api.before({ $0.fields?["name"] == AnyHashable("claude-walter@example.com") }) { api in
            api.nextWrites(.refuse(status: 409))
            api.before({ $0.isListing && $0.pool == .work }) { $0.setUnreachable(.work) }
        }

        try await bench.runToTheEnd(.changePriorities)

        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.kind == .notVerified)
        #expect(outcome.hadRefusedWrite)
        let result = PrioritiesWording.result(of: outcome, for: .claude, in: .work)
        #expect(result.title == "Could not verify Claude priorities in Work")
        #expect(
            result.body
                == "Work accepted only part of the change and did not answer afterwards: not verified. Nothing was restored.")
        // Nenhuma reposição às cegas.
        #expect(bench.api.actionRequests.count == 2)
        #expect(bench.api.credential("dora@example.org", in: .work)?.priority == 2)
        #expect(bench.log.outcomes == [.notVerified])
    }

    @Test("Mudar prioridades com a primeira escrita recusada e o pool alvo por ler depois: fica «did not confirm»")
    func prioritiesRefusedWithTheTargetNotReadAfter() async throws {
        let bench = DriverBench()
        bench.slot.action = .changePriorities
        bench.slot.changes = Self.twoPriorities
        bench.api.nextWrites(.refuse(status: 409))
        Self.atTheVerification(bench) { $0.setUnreachable(.work) }

        try await bench.runToTheEnd(.changePriorities)

        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.kind == .notApplied)
        let result = PrioritiesWording.result(of: outcome, for: .claude, in: .work)
        #expect(result.title == "Could not change Claude priorities in Work")
        // O texto da ask 37 é só de desativar e reativar (ADR 0003).
        #expect(result.body == "Work did not confirm the change. Nothing changed.")
        // A escrita recusada para as seguintes.
        #expect(bench.api.actionRequests.count == 1)
    }

    @Test("Mudar prioridades com as escritas todas aceites e o pool alvo por ler depois: mantém «accepted the change»")
    func prioritiesAllAcceptedWithTheTargetNotReadAfter() async throws {
        let bench = DriverBench()
        bench.slot.action = .changePriorities
        bench.slot.changes = Self.twoPriorities
        bench.api.before({ $0.fields?["name"] == AnyHashable("claude-walter@example.com") }) { api in
            api.before({ $0.isListing && $0.pool == .work }) { $0.setUnreachable(.work) }
        }

        try await bench.runToTheEnd(.changePriorities)

        let outcome = try #require(bench.slot.outcomes.first)
        #expect(!outcome.hadRefusedWrite)
        #expect(
            PrioritiesWording.result(of: outcome, for: .claude, in: .work).body
                == "Work accepted the change and did not answer afterwards: not verified. Nothing was restored.")
    }

    // MARK: - A escrita que ficou sem resposta

    @Test("Uma escrita sem resposta com o pool como estava: a ação não se fez, mas ainda pode ser aplicada")
    func aWriteWithoutAnAnswerWithThePoolAsItWas() async throws {
        let bench = DriverBench()
        bench.api.nextWrites(.dropWithoutAnswer)

        try await bench.runToTheEnd()

        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.kind == .mayStillBeApplied)
        #expect(outcome.hadUnansweredWrite)
        #expect(bench.api.actionRequests.count == 1)
        #expect(bench.log.outcomes == [.notApplied])
    }

    @Test("Reativar com a escrita sem resposta e a conta ainda desativada: ainda pode ser aplicada")
    func enablingWithoutAnAnswer() async throws {
        var pools = DriverBench.pools
        pools[.work]![0].disabled = true
        let bench = DriverBench(pools)
        bench.slot.action = .enable
        bench.slot.changes = { run in [RequestedChange(run.account.credentialName, disabled: false)] }
        bench.api.nextWrites(.dropWithoutAnswer)

        try await bench.runToTheEnd(.enable)

        #expect(bench.slot.outcomes.first?.kind == .mayStillBeApplied)
        #expect(bench.api.actionRequests.count == 1)
    }

    @Test("Mudar prioridades com a escrita sem resposta e a ordem como estava: ainda pode ser aplicada")
    func prioritiesWithoutAnAnswer() async throws {
        let bench = DriverBench()
        bench.slot.action = .changePriorities
        bench.slot.changes = Self.twoPriorities
        bench.api.nextWrites(.dropWithoutAnswer)

        try await bench.runToTheEnd(.changePriorities)

        #expect(bench.slot.outcomes.first?.kind == .mayStillBeApplied)
        #expect(bench.api.actionRequests.count == 1)
    }

    @Test("A conta aceite repõe-se; a que ficou sem resposta, como estava, ainda pode ser aplicada")
    func aWriteWithoutAnAnswerAfterAnAppliedOne() async throws {
        let bench = DriverBench()
        bench.slot.action = .changePriorities
        bench.slot.changes = Self.twoPriorities
        // A da Dora é aplicada; a do Walter fica sem resposta e não se aplica.
        bench.api.before({ $0.fields?["name"] == AnyHashable("claude-walter@example.com") }) {
            $0.nextWrites(.dropWithoutAnswer)
        }

        try await bench.runToTheEnd(.changePriorities)

        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.kind == .mayStillBeApplied)
        #expect(
            bench.api.actionRequests.dropFirst(2).map(\.fields) == [["name": "claude-dora@example.org", "priority": 1]])
        #expect(bench.api.credential("dora@example.org", in: .work)?.priority == 1)
        #expect(bench.log.outcomes == [.notApplied])
    }

    @Test("Uma escrita recusada continua a dar «Nothing changed.»: aí é um facto")
    func aRefusedWriteIsNotApplied() async throws {
        let bench = DriverBench()
        bench.api.nextWrites(.refuse(status: 500))

        try await bench.runToTheEnd()

        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.kind == .notApplied)
        #expect(!outcome.hadUnansweredWrite)
    }

    // MARK: - A alteração aplicada e desfeita antes da verificação

    @Test("Uma escrita aceite com o pool como antes mantém «… did not confirm the change. Nothing changed.»")
    func anAcceptedWriteWithThePoolAsBefore() async throws {
        let bench = DriverBench()
        bench.api.nextWrites(.acceptWithoutApplying)

        try await bench.runToTheEnd()

        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.kind == .notApplied)
        #expect(bench.api.actionRequests.count == 1)
        #expect(bench.log.outcomes == [.notApplied])
    }

    // MARK: - Outro provider no pool alvo

    @Test("Uma conta de outro provider que muda no pool alvo durante a escrita não desfaz a ação")
    func anotherProviderChangingInTheTargetDoesNotUndoTheAction() async throws {
        let bench = DriverBench()
        bench.api.before({ $0.method == .patch }) { api in
            api.change("carla@example.com", in: .work) { $0.disabled = true }
        }

        try await bench.runToTheEnd()

        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.kind == .done)
        #expect(bench.api.actionRequests.count == 1)
        #expect(bench.api.credential("walter@example.com", in: .work)?.disabled == true)
        #expect(bench.api.credential("carla@example.com", in: .work)?.disabled == true)
        #expect(bench.log.outcomes == [.done])
    }

    @Test("Uma conta de outro provider que entra no pool alvo durante a mudança de prioridades não a desfaz")
    func anotherProviderJoiningTheTargetDoesNotUndoTheAction() async throws {
        let bench = DriverBench()
        bench.slot.action = .changePriorities
        bench.slot.changes = Self.twoPriorities
        bench.api.before({ $0.method == .patch }) { api in
            api.add(FakeCredential("otto@example.org", provider: "codex", priority: nil), to: .work)
        }

        try await bench.runToTheEnd(.changePriorities)

        #expect(bench.slot.outcomes.first?.kind == .done)
        #expect(bench.api.actionRequests.count == 2)
        #expect(bench.log.outcomes == [.done])
    }

    @Test("Uma conta ilegível de outro provider que aparece no pool alvo durante a escrita não desfaz a ação")
    func anUnreadableAccountOfAnotherProviderDoesNotUndoTheAction() async throws {
        let bench = DriverBench()
        bench.api.before({ $0.method == .patch }) { api in
            var unreadable = FakeCredential("otto@example.org", provider: "codex", priority: nil)
            unreadable.email = ""
            api.add(unreadable, to: .work)
        }

        try await bench.runToTheEnd()

        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.kind == .done)
        #expect(bench.api.actionRequests.count == 1)
        #expect(bench.api.credential("walter@example.com", in: .work)?.disabled == true)
        #expect(bench.log.outcomes == [.done])
    }

    @Test("Uma conta da própria ação que fica ilegível durante a escrita continua a dar alvo perdido")
    func theActionsOwnAccountBecomingUnreadableIsALostTarget() async throws {
        let bench = DriverBench()
        bench.api.before({ $0.method == .patch }) { api in
            api.before({ $0.isListing && $0.pool == .work }) {
                $0.change("walter@example.com", in: .work) { $0.email = "" }
            }
        }

        try await bench.runToTheEnd()

        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.kind == .notRestored)
        // Sem alvo, nada se repõe.
        #expect(bench.api.actionRequests.count == 1)
        #expect(bench.log.outcomes == [.notRestored])
    }
}
