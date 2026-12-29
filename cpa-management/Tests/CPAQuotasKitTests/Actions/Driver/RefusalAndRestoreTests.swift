import Foundation
import Synchronization
import Testing

@testable import CPAQuotasKit

// O que o caminho comum faz quando as coisas não correm como pedido: a recusa
// por o estado ter mudado, a escrita que falha ou fica sem resposta, a reposição
// e a reposição que falha. Sempre com o falso da API de gestão.

private let statusPath = "/v8/management/credentials/status"
private let fieldsPath = "/v8/management/credentials/fields"

@MainActor
@Suite("O caminho comum: a recusa, a reposição e a escrita sem resposta")
struct RefusalAndRestoreTests {
    // MARK: - A recusa por o estado ter mudado

    @Test("Se o pool alvo mudou desde a confirmação, o condutor não escreve nada e diz o que mudou")
    func refusesWhenTheTargetChangedSinceTheConfirmation() async throws {
        let bench = DriverBench()
        bench.driver.start(.disable, on: try await bench.account())
        let confirmation = await bench.confirmation()
        // Entre a confirmação e o gesto, outra conta do Work fica desativada.
        bench.api.change("dora@example.org", in: .work) { $0.disabled = true }

        confirmation?.confirm()
        await eventually("a recusa aparece") {
            if case .changed = bench.driver.phase { true } else { false }
        }

        guard case .changed(let changed) = bench.driver.phase else { return }
        #expect(changed.pool == .work)
        #expect(changed.changes.count == 1)
        guard case .state(let account, was: .active) = changed.changes.first else {
            Issue.record("a recusa devia dizer que a conta mudou de estado")
            return
        }
        #expect(account.maskedAddress == "d…@example.org")
        #expect(account.state == .disabled)
        #expect(bench.api.actionRequests.isEmpty)
        #expect(bench.log.events.isEmpty)
        #expect(bench.driver.phase?.isRunning == false)
    }

    @Test("«Review» volta à confirmação com o estado novo, e a nova confirmação aplica")
    func reviewShowsTheNewStateAndConfirmsAgain() async throws {
        let bench = DriverBench()
        bench.driver.start(.disable, on: try await bench.account())
        let first = await bench.confirmation()
        bench.api.change("dora@example.org", in: .work) { $0.disabled = true }
        first?.confirm()
        await eventually("a recusa aparece") {
            if case .changed = bench.driver.phase { true } else { false }
        }

        bench.driver.review()
        let second = await bench.confirmation(2)

        // A segunda confirmação conta com a conta que entretanto ficou desativada.
        #expect(bench.slot.shown[1].listing.accounts.first { $0.maskedAddress == "d…@example.org" }?.state == .disabled)
        #expect(bench.api.actionRequests.isEmpty)

        second?.confirm()
        await bench.end()

        #expect(bench.slot.outcomes.first?.kind == .done)
        #expect(bench.api.actionRequests.count == 1)
        #expect(bench.log.outcomes == [.done])
    }

    @Test("«Cancel» na recusa fecha a janela sem escrever nada")
    func cancellingAtTheRefusalWritesNothing() async throws {
        let bench = DriverBench()
        bench.driver.start(.disable, on: try await bench.account())
        let confirmation = await bench.confirmation()
        bench.api.change("dora@example.org", in: .work) { $0.priority = 9 }
        confirmation?.confirm()
        await eventually("a recusa aparece") {
            if case .changed = bench.driver.phase { true } else { false }
        }

        bench.driver.close()
        await eventually("a janela fecha") { bench.driver.phase == nil }

        #expect(bench.api.actionRequests.isEmpty)
        #expect(bench.log.events.isEmpty)
    }

    @Test("A recusa diz cada coisa que mudou: uma conta que saiu, uma que entrou e uma prioridade")
    func theRefusalListsEveryChange() async throws {
        let bench = DriverBench()
        bench.driver.start(.disable, on: try await bench.account())
        let confirmation = await bench.confirmation()
        // Todas em contas Claude, o provider da ação.
        bench.api.change("walter@example.com", in: .work) { $0.priority = 5 }
        bench.api.remove("dora@example.org", from: .work)
        bench.api.add(FakeCredential("nuno@example.org"), to: .work)

        confirmation?.confirm()
        await eventually("a recusa aparece") {
            if case .changed = bench.driver.phase { true } else { false }
        }

        guard case .changed(let changed) = bench.driver.phase else { return }
        let told = changed.changes.map { change -> String in
            switch change {
            case .left(let account): "left \(account.maskedAddress)"
            case .joined(let account): "joined \(account.maskedAddress)"
            case .state(let account, _): "state \(account.maskedAddress)"
            case .priority(let account, let was): "priority \(account.maskedAddress) \(was)→\(account.priority)"
            }
        }
        #expect(told == ["priority w…@example.com 2→5", "left d…@example.org", "joined n…@example.org"])
    }

    @Test("Uma mudança numa conta de outro provider do pool alvo não trava a ação: a escrita sai")
    func anotherProviderInTheTargetPoolDoesNotRefuse() async throws {
        let bench = DriverBench()
        bench.driver.start(.disable, on: try await bench.account())
        let confirmation = await bench.confirmation()
        // Entre a confirmação e o gesto, a conta Codex do Work fica desativada,
        // muda de prioridade, e entra outra conta Codex.
        bench.api.change("carla@example.com", in: .work) {
            $0.disabled = true
            $0.priority = 4
        }
        bench.api.add(FakeCredential("rui@example.org", provider: "codex", priority: nil), to: .work)

        confirmation?.confirm()
        await bench.end()

        // Não houve recusa: a escrita saiu, e a verificação conta a mudança da
        // conta Codex como estava antes de escrever.
        #expect(bench.slot.confirmations.count == 1)
        #expect(bench.api.actionRequests.map(\.fields) == [["name": "claude-walter@example.com", "disabled": true]])
        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.kind == .done)
        #expect(outcome.changedPools.isEmpty)
        #expect(bench.log.outcomes == [.done])
    }

    @Test("Uma conta de outro provider que saiu do pool alvo também não trava a ação")
    func anotherProviderLeavingTheTargetPoolDoesNotRefuse() async throws {
        let bench = DriverBench()
        bench.driver.start(.disable, on: try await bench.account())
        let confirmation = await bench.confirmation()
        bench.api.remove("carla@example.com", from: .work)

        confirmation?.confirm()
        await bench.end()

        #expect(bench.api.actionRequests.count == 1)
        #expect(bench.slot.outcomes.first?.kind == .done)
    }

    @Test("Com mudanças nos dois providers do pool alvo, a recusa diz só as do provider da ação")
    func theRefusalListsOnlyTheActionsProvider() async throws {
        let bench = DriverBench()
        bench.driver.start(.disable, on: try await bench.account())
        let confirmation = await bench.confirmation()
        bench.api.change("carla@example.com", in: .work) { $0.disabled = true }
        bench.api.change("dora@example.org", in: .work) { $0.priority = 5 }

        confirmation?.confirm()
        await eventually("a recusa aparece") {
            if case .changed = bench.driver.phase { true } else { false }
        }

        guard case .changed(let changed) = bench.driver.phase else { return }
        #expect(changed.changes.count == 1)
        guard case .priority(let account, was: 1) = changed.changes.first else {
            Issue.record("a recusa devia dizer só a prioridade da Dora")
            return
        }
        #expect(account.maskedAddress == "d…@example.org")
        #expect(bench.api.actionRequests.isEmpty)
        #expect(bench.log.events.isEmpty)
    }

    @Test("Outro pool que muda entre a confirmação e a escrita não trava a ação: a verificação di-lo")
    func anotherPoolChangingBeforeTheWriteDoesNotRefuse() async throws {
        let bench = DriverBench()
        bench.driver.start(.disable, on: try await bench.account())
        let confirmation = await bench.confirmation()
        // O mesmo provider, noutro pool: não é o pool alvo.
        bench.api.change("ana@example.com", in: .personal) { $0.disabled = true }

        confirmation?.confirm()
        await bench.end()

        #expect(bench.slot.confirmations.count == 1)
        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.kind == .restored)
        #expect(outcome.changedPools == [.personal])
        #expect(bench.log.outcomes == [.restored])
    }

    @Test("Uma medição que mudou não é o estado ter mudado: a ação segue")
    func readingsAloneAreNotAChange() async throws {
        let bench = DriverBench()
        bench.api.change("dora@example.org", in: .work) { $0.usedPercent = 59 }
        bench.driver.start(.disable, on: try await bench.account())
        let confirmation = await bench.confirmation()
        let shown = bench.slot.shown[0].listing.accounts.first { $0.maskedAddress == "d…@example.org" }
        // Entre a confirmação e o gesto, a outra conta gasta quota.
        bench.api.change("dora@example.org", in: .work) { $0.usedPercent = 80 }

        confirmation?.confirm()
        await bench.end()

        // A leitura antes de escrever trouxe a medição nova, e não foi por isso que recusou.
        let reread = bench.slot.runs[0].listing.accounts.first { $0.maskedAddress == "d…@example.org" }
        #expect(shown?.windows.first?.reading.remainingPercent.rounded() == 41)
        #expect(reread?.windows.first?.reading.remainingPercent.rounded() == 20)
        #expect(bench.slot.outcomes.first?.kind == .done)
    }

    // MARK: - A escrita que falha

    @Test("Uma escrita recusada que deixa o pool como estava não se faz, e não há nada a repor")
    func aRefusedWriteThatChangedNothingIsNotApplied() async throws {
        let bench = DriverBench()
        bench.api.nextWrites(.refuse(status: 500))

        try await bench.runToTheEnd()

        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.kind == .notApplied)
        #expect(outcome.unchangedPools == [.personal, .studio])
        // Um só pedido de escrita: nem se repete, nem se repõe o que não mudou.
        #expect(bench.api.actionRequests.count == 1)
        #expect(bench.api.credential("walter@example.com", in: .work)?.disabled == false)
        #expect(bench.log.outcomes == [.notApplied])
    }

    @Test("Uma escrita que o pool aceita sem aplicar não se dá por feita")
    func anAcceptedWriteThatWasNotAppliedIsNotDone() async throws {
        let bench = DriverBench()
        bench.api.nextWrites(.acceptWithoutApplying)

        try await bench.runToTheEnd()

        #expect(bench.slot.outcomes.first?.kind == .notApplied)
        #expect(bench.api.actionRequests.count == 1)
    }

    // MARK: - A escrita sem resposta

    @Test("Uma escrita sem resposta que foi aplicada: o condutor volta a ler, dá-a por feita e não a reenvia")
    func aWriteWithoutAnAnswerThatWasApplied() async throws {
        let bench = DriverBench()
        bench.api.nextWrites(.applyWithoutAnswer)

        try await bench.runToTheEnd()

        #expect(bench.slot.outcomes.first?.kind == .done)
        #expect(bench.api.actionRequests.count == 1)
        // Depois da escrita sem resposta vêm só leituras.
        let afterWrite = bench.api.requests.drop { $0.method != .patch }.dropFirst()
        #expect(afterWrite.count == 3)
        #expect(afterWrite.allSatisfy { $0.isListing })
        #expect(bench.log.outcomes == [.done])
    }

    @Test("Uma escrita sem resposta que não foi aplicada: o condutor volta a ler e nunca reenvia às cegas")
    func aWriteWithoutAnAnswerThatWasNotApplied() async throws {
        let bench = DriverBench()
        bench.api.nextWrites(.dropWithoutAnswer)

        try await bench.runToTheEnd()

        // A escrita pode ainda chegar ao serviço: a ação não se fez, mas não se
        // diz que nada mudou (ADR 0021).
        #expect(bench.slot.outcomes.first?.kind == .mayStillBeApplied)
        #expect(bench.api.actionRequests.count == 1)
        #expect(bench.api.credential("walter@example.com", in: .work)?.disabled == false)
        #expect(bench.log.outcomes == [.notApplied])
    }

    @Test("Depois de uma escrita sem resposta, as escritas seguintes da mesma ação não se enviam")
    func afterAWriteWithoutAnAnswerNoFurtherWriteIsSent() async throws {
        let bench = DriverBench()
        bench.slot.action = .changePriorities
        bench.slot.changes = { _ in
            [
                RequestedChange(CredentialName("claude-dora@example.org"), priority: 2),
                RequestedChange(CredentialName("claude-walter@example.com"), priority: 1),
            ]
        }
        bench.api.nextWrites(.dropWithoutAnswer)

        try await bench.runToTheEnd(.changePriorities)

        #expect(bench.slot.outcomes.first?.kind == .mayStillBeApplied)
        #expect(bench.api.actionRequests.map(\.fields) == [["name": "claude-dora@example.org", "priority": 2]])
    }

    // MARK: - A reposição

    @Test("Se outro pool mudou durante a ação, o condutor repõe o alvo com os valores registados e verifica")
    func restoresWhenAnotherPoolChanged() async throws {
        let bench = DriverBench()
        // Enquanto a app escreve no Work, alguém mexe no Personal.
        bench.api.before({ $0.method == .patch }) { api in
            api.change("ana@example.com", in: .personal) { $0.disabled = true }
        }

        try await bench.runToTheEnd()

        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.kind == .restored)
        #expect(outcome.changedPools == [.personal])
        #expect(outcome.unchangedPools == [.studio])
        #expect(
            bench.api.actionRequests.map(\.fields) == [
                ["name": "claude-walter@example.com", "disabled": true],
                ["name": "claude-walter@example.com", "disabled": false],
            ])
        #expect(bench.api.actionRequests.allSatisfy { $0.path == statusPath && $0.pool == .work })
        #expect(bench.api.credential("walter@example.com", in: .work)?.disabled == false)
        // Depois de repor, volta a ler os três pools.
        #expect(bench.api.requests.suffix(3).allSatisfy { $0.isListing })
        #expect(outcome.lastReading.accounts.first { $0.maskedAddress == "w…@example.com" }?.state == .active)
        #expect(bench.log.outcomes == [.restored])
    }

    @Test("Uma mudança de várias contas que falha a meio repõe só as contas já alteradas")
    func aChangeThatFailsMidwayRestoresTheAccountsAlreadyChanged() async throws {
        let bench = DriverBench()
        bench.slot.action = .changePriorities
        bench.slot.changes = { _ in
            [
                RequestedChange(CredentialName("claude-dora@example.org"), priority: 2),
                RequestedChange(CredentialName("claude-walter@example.com"), priority: 1),
            ]
        }
        bench.api.nextWrites(.applyWithoutAnswer)
        // A primeira escrita fica aplicada sem resposta: a segunda não se envia.

        try await bench.runToTheEnd(.changePriorities)

        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.kind == .restored)
        #expect(
            bench.api.actionRequests.map(\.fields) == [
                ["name": "claude-dora@example.org", "priority": 2],
                ["name": "claude-dora@example.org", "priority": 1],
            ])
        #expect(bench.api.actionRequests.allSatisfy { $0.path == fieldsPath })
        #expect(bench.api.credential("dora@example.org", in: .work)?.priority == 1)
        #expect(bench.api.credential("walter@example.com", in: .work)?.priority == 2)
        #expect(bench.api.credential("dora@example.org", in: .work)?.extraFields.isEmpty == true)
        #expect(bench.log.outcomes == [.restored])
    }

    @Test("Os passos de uma ação reposta passam pela reposição e por uma nova verificação")
    func theStepsOfARestoredAction() async throws {
        let bench = DriverBench()
        bench.api.before({ $0.method == .patch }) { api in
            api.change("ana@example.com", in: .personal) { $0.disabled = true }
            // A leitura depois de repor fica a meio: é aí que se olha para a janela.
            api.before({ $0.method == .patch }) { api in api.hold { $0.isListing } }
        }
        bench.driver.start(.disable, on: try await bench.account())
        await bench.confirmation()?.confirm()

        var seen: ActionSteps?
        await eventually("os passos chegam à verificação depois de repor") {
            guard case .steps(let steps) = bench.driver.phase, steps.steps.count == 5 else { return false }
            seen = steps
            return true
        }
        bench.api.release()
        await bench.end()

        #expect(
            seen?.steps.map(\.kind) == [
                .targetUnchanged(.work), .writing("Probing…"), .verifying, .restoring, .verifying,
            ])
    }

    // MARK: - A reposição que falha

    @Test("Se repor também falhar, o condutor diz que não repôs e em que estado ficou a conta na última leitura")
    func aRestoreThatFails() async throws {
        let bench = DriverBench()
        bench.api.before({ $0.method == .patch }) { api in
            api.change("ana@example.com", in: .personal) { $0.disabled = true }
            // A escrita da ação passa; a da reposição é recusada.
            api.before({ $0.method == .patch }) { $0.nextWrites(.refuse(status: 500)) }
        }

        try await bench.runToTheEnd()

        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.kind == .notRestored)
        #expect(outcome.lastReading.accounts.first { $0.maskedAddress == "w…@example.com" }?.state == .disabled)
        #expect(outcome.changedPools == [.personal])
        #expect(bench.api.actionRequests.count == 2)
        #expect(bench.api.credential("walter@example.com", in: .work)?.disabled == true)
        #expect(bench.log.outcomes == [.notRestored])
    }

    @Test("Se o pool alvo deixar de responder depois da escrita, o condutor não repõe nada às cegas")
    func theTargetStopsAnsweringAfterTheWrite() async throws {
        let bench = DriverBench()
        bench.api.before({ $0.method == .patch }) { api in
            // A escrita é aplicada, e a partir daí o Work não responde a mais nada.
            api.before({ $0.isListing && $0.pool == .work }) { $0.setUnreachable(.work) }
        }

        try await bench.runToTheEnd()

        // Sem saber como ficou, para: não verificou e não repõe (ADR 0021).
        #expect(bench.slot.outcomes.first?.kind == .notVerified)
        #expect(bench.api.actionRequests.map(\.fields) == [["name": "claude-walter@example.com", "disabled": true]])
        #expect(bench.log.outcomes == [.notVerified])
    }

    @Test("Uma conta que falha ao repor não deixa as outras por repor")
    func aRestoreGoesOnAfterAnAccountFails() async throws {
        let bench = DriverBench()
        bench.slot.action = .changePriorities
        bench.slot.changes = { _ in
            [
                RequestedChange(CredentialName("claude-dora@example.org"), priority: 2),
                RequestedChange(CredentialName("claude-walter@example.com"), priority: 1),
            ]
        }
        // As duas escritas passam, outro pool muda, e a primeira reposição é recusada.
        bench.api.before({ $0.fields?["name"] == AnyHashable("claude-walter@example.com") }) { api in
            api.change("ana@example.com", in: .personal) { $0.disabled = true }
            api.before({ $0.method == .patch }) { $0.nextWrites(.refuse(status: 500)) }
        }

        try await bench.runToTheEnd(.changePriorities)

        #expect(bench.slot.outcomes.first?.kind == .notRestored)
        // Repõe da última conta escrita para a primeira, e tenta as duas.
        #expect(
            bench.api.actionRequests.dropFirst(2).map(\.fields) == [
                ["name": "claude-walter@example.com", "priority": 2],
                ["name": "claude-dora@example.org", "priority": 1],
            ])
        #expect(bench.api.credential("dora@example.org", in: .work)?.priority == 1)
        #expect(bench.api.credential("walter@example.com", in: .work)?.priority == 1)
    }

    // MARK: - A chave rejeitada e o bloqueio numa escrita

    private static let twoPriorities: @MainActor (ActionRun) -> [RequestedChange] = { _ in
        [
            RequestedChange(CredentialName("claude-dora@example.org"), priority: 2),
            RequestedChange(CredentialName("claude-walter@example.com"), priority: 1),
        ]
    }

    /// A segunda escrita da ação, a da conta do Walter.
    private static let secondWrite: @Sendable (ManagementRequest) -> Bool = {
        $0.fields?["name"] == AnyHashable("claude-walter@example.com")
    }

    @Test("Se uma escrita levar um 401, a verificação não volta a enviar a chave rejeitada")
    func aRejectedKeyAtTheWriteIsNotSentAgainByTheVerification() async throws {
        let bench = DriverBench()
        bench.api.nextWrites(.refuse(status: 401))

        try await bench.runToTheEnd()

        #expect(bench.slot.outcomes.first?.kind == .notApplied)
        #expect(bench.api.requests(to: .work, after: { $0.method == .patch }).isEmpty)
        // Os outros pools continuam a ser lidos.
        #expect(bench.api.requests.suffix(2).map(\.pool).sorted { $0.name < $1.name } == [.personal, .studio])
        // E o painel fica a saber porquê.
        #expect(bench.store.state.pools[.work]?.status == .noAccess(.keyRejected))
    }

    @Test("Se a segunda escrita levar um 401, a app não repõe a primeira com a chave rejeitada")
    func noRestoreAfterARejectedKey() async throws {
        let bench = DriverBench()
        bench.slot.action = .changePriorities
        bench.slot.changes = Self.twoPriorities
        // A primeira escrita é aplicada; a segunda leva o 401.
        bench.api.before(Self.secondWrite) { $0.nextWrites(.refuse(status: 401)) }

        try await bench.runToTheEnd(.changePriorities)

        // Sem acesso, o Work fica por ler depois da escrita: a app não verificou
        // e não repõe nada (ADR 0021).
        #expect(bench.slot.outcomes.first?.kind == .notVerified)
        #expect(bench.api.actionRequests.count == 2)
        #expect(bench.api.requests(to: .work, after: Self.secondWrite).isEmpty)
        // A primeira conta ficou alterada: é o que o resultado tem de dizer.
        #expect(bench.api.credential("dora@example.org", in: .work)?.priority == 2)
    }

    @Test("Uma escrita aplicada e a seguinte recusada, com o alvo por ler depois: não verificou e não repõe nada")
    func noRestoreAfterARefusedWriteWithTheTargetUnread() async throws {
        let bench = DriverBench()
        bench.slot.action = .changePriorities
        bench.slot.changes = Self.twoPriorities
        // A primeira escrita é aplicada; a segunda é recusada, sem o pool
        // rejeitar a chave, e a partir daí o Work não responde a mais nada.
        bench.api.before(Self.secondWrite) { api in
            api.nextWrites(.refuse(status: 500))
            api.before({ $0.isListing && $0.pool == .work }) { $0.setUnreachable(.work) }
        }

        try await bench.runToTheEnd(.changePriorities)

        // Sem o Work lido depois da escrita, não se sabe o que ficou (ADR 0021).
        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.kind == .notVerified)
        #expect(!outcome.wasWrittenBack)
        // Só as duas escritas da ação: nenhuma reposição.
        #expect(
            bench.api.actionRequests.map(\.fields) == [
                ["name": "claude-dora@example.org", "priority": 2],
                ["name": "claude-walter@example.com", "priority": 1],
            ])
        #expect(bench.api.credential("dora@example.org", in: .work)?.priority == 2)
        #expect(bench.api.credential("walter@example.com", in: .work)?.priority == 2)
        #expect(bench.log.outcomes == [.notVerified])
    }

    @Test("Se uma reposição levar um bloqueio, nem a reposição seguinte nem a verificação são enviadas")
    func aBanAtTheRestoreStopsEverything() async throws {
        let bench = DriverBench()
        bench.slot.action = .changePriorities
        bench.slot.changes = Self.twoPriorities
        bench.api.before(Self.secondWrite) { api in
            api.change("ana@example.com", in: .personal) { $0.disabled = true }
            api.before({ $0.method == .patch }) { $0.nextWrites(.ban) }
        }

        try await bench.runToTheEnd(.changePriorities)

        #expect(bench.slot.outcomes.first?.kind == .notRestored)
        // As duas escritas da ação e uma só reposição, a que levou o bloqueio.
        #expect(bench.api.actionRequests.count == 3)
        let ban = bench.api.actionRequests[2]
        #expect(bench.api.requests(to: .work, after: { $0 == ban }).isEmpty)
        guard case .noAccess(.blocked) = bench.store.state.pools[.work]?.status else {
            Issue.record("o painel devia mostrar o Work bloqueado")
            return
        }
    }

    @Test("Se uma reposição levar um 401, a app não lhe envia a seguinte nem a verificação")
    func aRestoreStopsWhenTheKeyIsRejected() async throws {
        let bench = DriverBench()
        bench.slot.action = .changePriorities
        bench.slot.changes = Self.twoPriorities
        bench.api.before(Self.secondWrite) { api in
            api.change("ana@example.com", in: .personal) { $0.disabled = true }
            api.before({ $0.method == .patch }) { $0.nextWrites(.refuse(status: 401)) }
        }

        try await bench.runToTheEnd(.changePriorities)

        #expect(bench.slot.outcomes.first?.kind == .notRestored)
        // As duas escritas da ação e uma só reposição: a segunda não saiu.
        #expect(bench.api.actionRequests.count == 3)
        let rejected = bench.api.actionRequests[2]
        #expect(rejected.fields == ["name": "claude-walter@example.com", "priority": 2])
        #expect(bench.api.requests(to: .work, after: { $0 == rejected }).isEmpty)
    }

    // MARK: - Quando não há nada a repor

    @Test("Se a conta sair do pool entre a releitura e a escrita, a janela diz que já não está lá, sem repor nada")
    func theAccountVanishesBeforeTheWrite() async throws {
        let bench = DriverBench()
        let account = try await bench.account()
        var steps: [ActionStep.Kind] = []
        bench.api.before({ $0.method == .patch }) { $0.remove("walter@example.com", from: .work) }

        bench.driver.start(.disable, on: account)
        await bench.confirmation()?.confirm()
        await eventually("a ação acaba") {
            if case .steps(let shown) = bench.driver.phase { steps = shown.steps.map(\.kind) }
            return bench.stop != nil
        }

        guard case .accountNotFound(let gone) = bench.stop else {
            Issue.record("a janela devia dizer que a conta já não está no pool")
            return
        }
        #expect(gone.maskedAddress == "w…@example.com")
        #expect(!steps.contains(.restoring))
        #expect(bench.api.actionRequests.count == 1)
        #expect(bench.log.outcomes == [.notApplied])
    }

    @Test("Se o `name` ficar repetido durante a escrita, a ação para sem repor: não se sabe em que conta escrever")
    func theNameBecomesDuplicatedDuringTheWrite() async throws {
        let bench = DriverBench()
        bench.api.nextWrites(.refuse(status: 500))
        bench.api.before({ $0.method == .patch }) { $0.add(FakeCredential("walter@example.com", priority: 2), to: .work) }

        try await bench.runToTheEnd()

        #expect(bench.stop == .unavailable(.account(.duplicateAccount), in: .work))
        #expect(bench.api.actionRequests.count == 1)
        #expect(bench.slot.outcomes.isEmpty)
    }

    @Test("Uma escrita aceite numa conta cujo `name` ficou repetido não se consegue repor, e a janela não diz que nada mudou")
    func anAcceptedWriteOnANameThatBecameDuplicated() async throws {
        let bench = DriverBench()
        bench.api.before({ $0.method == .patch }) { $0.add(FakeCredential("walter@example.com", priority: 2), to: .work) }

        try await bench.runToTheEnd()

        #expect(bench.stop == nil)
        #expect(bench.slot.outcomes.first?.kind == .notRestored)
        #expect(bench.log.outcomes == [.notRestored])
        // Sem alvo, não se escreve mais nada.
        #expect(bench.api.actionRequests.count == 1)
    }

    @Test("Uma conta que saiu a meio de uma mudança de várias, com a reposição da outra a falhar: não repôs")
    func anAccountVanishesMidwayAndTheRestoreFails() async throws {
        let bench = DriverBench()
        bench.slot.action = .changePriorities
        bench.slot.changes = Self.twoPriorities
        // A primeira escrita é aplicada; a conta da segunda sai do pool; a reposição é recusada.
        bench.api.before(Self.secondWrite) { api in
            api.remove("walter@example.com", from: .work)
            api.before({ $0.method == .patch }) { $0.nextWrites(.refuse(status: 500)) }
        }

        try await bench.runToTheEnd(.changePriorities)

        #expect(bench.stop == nil)
        #expect(bench.slot.outcomes.first?.kind == .notRestored)
        #expect(bench.api.credential("dora@example.org", in: .work)?.priority == 2)
        #expect(bench.log.outcomes == [.notRestored])
    }

    @Test("Uma conta escrita que sai do pool durante a reposição não se dá por reposta e verificada")
    func anAccountVanishesDuringTheRestore() async throws {
        let bench = DriverBench()
        bench.api.before({ $0.method == .patch }) { api in
            api.change("ana@example.com", in: .personal) { $0.disabled = true }
            // A reposição chega ao pool, e logo a seguir a conta sai dele.
            api.before({ $0.method == .patch }) { api in
                api.before({ $0.isListing && $0.pool == .work }) { $0.remove("walter@example.com", from: .work) }
            }
        }

        try await bench.runToTheEnd()

        #expect(bench.slot.outcomes.first?.kind == .notRestored)
        #expect(bench.log.outcomes == [.notRestored])
    }

    @Test("Uma conta recusada que saiu do pool não faz a reposição da outra falhar")
    func aRefusedAccountThatVanishedIsNotAFailedRestore() async throws {
        let bench = DriverBench()
        bench.slot.action = .changePriorities
        bench.slot.changes = Self.twoPriorities
        // A escrita da Dora é aceite; o Walter sai do pool mesmo antes da dele (404).
        bench.api.before(Self.secondWrite) { $0.remove("walter@example.com", from: .work) }

        try await bench.runToTheEnd(.changePriorities)

        #expect(bench.stop == nil)
        #expect(bench.slot.outcomes.first?.kind == .restored)
        #expect(bench.api.credential("dora@example.org", in: .work)?.priority == 1)
        #expect(bench.log.outcomes == [.restored])
    }

    @Test("Uma conta recusada que saiu, com a outra escrita aceite sem efeito: nada a repor, e nenhum octógono")
    func aRefusedAccountThatVanishedWithNothingToRestore() async throws {
        let bench = DriverBench()
        bench.slot.action = .changePriorities
        bench.slot.changes = Self.twoPriorities
        bench.api.nextWrites(.acceptWithoutApplying)
        bench.api.before(Self.secondWrite) { $0.remove("walter@example.com", from: .work) }

        try await bench.runToTheEnd(.changePriorities)

        #expect(bench.slot.outcomes.first?.kind == .notApplied)
        #expect(bench.api.actionRequests.count == 2)
        #expect(bench.log.outcomes == [.notApplied])
    }

    @Test("A reposição não escreve por cima do que outra pessoa mudou numa conta cuja escrita foi recusada")
    func theRestoreLeavesARefusedAccountAlone() async throws {
        let bench = DriverBench()
        bench.slot.action = .changePriorities
        bench.slot.changes = Self.twoPriorities
        // A escrita da Dora é aceite; alguém põe o Walter a 8 e o pool recusa a dele.
        bench.api.before(Self.secondWrite) { api in
            api.change("walter@example.com", in: .work) { $0.priority = 8 }
            api.nextWrites(.refuse(status: 500))
        }

        try await bench.runToTheEnd(.changePriorities)

        #expect(bench.slot.outcomes.first?.kind == .restored)
        // Só a conta já alterada é reposta.
        #expect(bench.api.actionRequests.dropFirst(2).map(\.fields) == [["name": "claude-dora@example.org", "priority": 1]])
        #expect(bench.api.credential("dora@example.org", in: .work)?.priority == 1)
        #expect(bench.api.credential("walter@example.com", in: .work)?.priority == 8)
    }

    @Test("O que outra pessoa mudou no pool alvo não faz a reposição falhar: conta o que a ação escreveu")
    func aThirdPartysChangeInTheTargetIsNotAFailedRestore() async throws {
        let bench = DriverBench()
        // Enquanto a app escreve, alguém muda a prioridade de outra conta do Work.
        bench.api.before({ $0.method == .patch }) { $0.change("dora@example.org", in: .work) { $0.priority = 7 } }

        try await bench.runToTheEnd()

        let outcome = try #require(bench.slot.outcomes.first)
        #expect(outcome.kind == .restored)
        #expect(bench.api.credential("walter@example.com", in: .work)?.disabled == false)
        #expect(bench.api.credential("dora@example.org", in: .work)?.priority == 7)
        #expect(bench.log.outcomes == [.restored])
    }

    @Test("Uma escrita recusada, com outra mudança no pool alvo: nada a repor, e nenhum passo de reposição")
    func aRefusedWriteWithAThirdPartysChange() async throws {
        let bench = DriverBench()
        bench.api.nextWrites(.refuse(status: 500))
        bench.api.before({ $0.method == .patch }) { $0.change("dora@example.org", in: .work) { $0.priority = 7 } }

        try await bench.runToTheEnd()

        #expect(bench.slot.outcomes.first?.kind == .notApplied)
        #expect(bench.api.actionRequests.count == 1)
        #expect(bench.log.outcomes == [.notApplied])
    }

    @Test("Uma escrita recusada com o alvo por ler depois: nada foi aplicado, e nada se volta a escrever")
    func aRefusedWriteWithTheTargetUnreadAfterwards() async throws {
        let bench = DriverBench()
        bench.api.nextWrites(.refuse(status: 500))
        bench.api.before({ $0.method == .patch }) { api in
            api.before({ $0.isListing && $0.pool == .work }) { $0.setUnreachable(.work) }
        }

        try await bench.runToTheEnd()

        #expect(bench.slot.outcomes.first?.kind == .notApplied)
        #expect(bench.api.actionRequests.count == 1)
        #expect(bench.log.outcomes == [.notApplied])
    }

    @Test("Se o pool alvo rejeitar a chave na escrita, nada foi aplicado e a app não lhe envia mais nenhuma escrita")
    func theTargetRejectsTheKeyAtTheWrite() async throws {
        let bench = DriverBench()
        bench.driver.start(.disable, on: try await bench.account())
        let confirmation = await bench.confirmation()
        // A leitura antes de escrever ainda sai com a chave certa; a seguir, a
        // guardada passa a ser uma que o pool rejeita.
        bench.api.before({ $0.isListing && $0.pool == .work }) { [keychain = bench.keychain] _ in
            keychain.store("wrong-fake-key", for: .work)
        }

        confirmation?.confirm()
        await bench.end()

        #expect(bench.slot.outcomes.first?.kind == .notApplied)
        #expect(bench.api.actionRequests.count == 1)
        // Só a escrita: a chave rejeitada não volta a ser enviada, nem para ler.
        #expect(bench.api.requests.count { $0.headers["Authorization"] == "Bearer wrong-fake-key" } == 1)
        #expect(bench.api.requests(to: .work, after: { $0.method == .patch }).isEmpty)
        #expect(bench.api.credential("walter@example.com", in: .work)?.disabled == false)
    }

    @Test("Com o alvo sem acesso depois de uma escrita sem resposta, a app não repõe com a chave rejeitada")
    func noRestoreWriteToATargetWithoutAccess() async throws {
        let bench = DriverBench()
        bench.api.nextWrites(.applyWithoutAnswer)
        bench.api.before({ $0.method == .patch }) { [keychain = bench.keychain] _ in
            // A escrita ainda sai com a chave certa; a seguir, a guardada passa a ser outra.
            keychain.store("wrong-fake-key", for: .work)
        }

        try await bench.runToTheEnd()

        // Sem acesso, o Work fica por ler depois da escrita: não verificou.
        #expect(bench.slot.outcomes.first?.kind == .notVerified)
        // Só a escrita da ação: nenhuma reposição foi enviada a um pool que rejeitou a chave.
        #expect(bench.api.actionRequests.count == 1)
        #expect(bench.api.requests.count { $0.pool == .work && $0.headers["Authorization"] == "Bearer wrong-fake-key" } == 1)
    }

    // MARK: - O registo de alterações

    @Test("A intenção fica no registo antes do primeiro pedido de escrita, e o desfecho no fim")
    func theIntentIsRecordedBeforeTheFirstWrite() async throws {
        let bench = DriverBench()
        let writesAtIntent = WritesSeen()
        bench.log.onIntent { [api = bench.api] in writesAtIntent.set(api.actionRequests.count) }
        bench.clock.advance(by: 90)

        try await bench.runToTheEnd()

        #expect(writesAtIntent.value == 0)
        let intent = try #require(bench.log.intents.first)
        #expect(bench.log.events == [.intent(intent), .outcome(.done, of: intent.id)])
        #expect(intent.time == bench.clock.now)
        #expect(intent.pool == .work)
        #expect(intent.provider == .claude)
        #expect(intent.action == .disable)
        #expect(intent.outcome == nil)
        // O que estava antes e o que se pediu, só nos campos que a ação muda.
        #expect(intent.accounts.count == 1)
        #expect(intent.accounts.first?.maskedAddress == "w…@example.com")
        #expect(intent.accounts.first?.before == ChangeLogFields(disabled: false))
        #expect(intent.accounts.first?.after == ChangeLogFields(disabled: true))
        #expect(try bench.log.entries().first?.outcome?.result == .done)
    }

    @Test("Se a intenção não ficar no registo, o condutor não escreve nada")
    func withoutTheIntentNothingIsWritten() async throws {
        let bench = DriverBench()
        bench.log.failToRecord()

        try await bench.runToTheEnd()

        #expect(bench.stop == .changeLogNotSaved(.work))
        #expect(bench.api.actionRequests.isEmpty)
        #expect(bench.slot.outcomes.isEmpty)
    }

    @Test("Uma ação recusada ou cancelada não deixa nada no registo")
    func aRefusedActionLeavesNothingInTheLog() async throws {
        let bench = DriverBench()
        bench.driver.start(.disable, on: try await bench.account())
        let confirmation = await bench.confirmation()
        bench.api.setUnreachable(.work)

        confirmation?.confirm()
        await bench.end()

        #expect(bench.stop == .targetUnreachable(.work))
        #expect(bench.log.events.isEmpty)
        #expect(bench.api.actionRequests.isEmpty)
    }
}

private final class WritesSeen: Sendable {
    private let seen = Mutex<Int?>(nil)

    var value: Int? { seen.withLock { $0 } }

    func set(_ count: Int) {
        seen.withLock { $0 = count }
    }
}
