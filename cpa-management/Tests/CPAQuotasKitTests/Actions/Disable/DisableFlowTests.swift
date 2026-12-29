import Foundation
import Testing

@testable import CPAQuotasKit

// Desativar e reativar, do gesto ao resultado, com o falso da API de gestão.

private let statusPath = "/v8/management/credentials/status"

@MainActor
@Suite("Desativar e reativar: do gesto ao resultado")
struct DisableFlowTests {
    @Test("«Disable…» e «Enable…» são comandos que a app oferece")
    func theAppOffersDisableAndEnable() {
        let bench = DisableBench()
        #expect(bench.driver.commands == [.disable, .enable])
    }

    @Test("O menu da conta da app oferece «Disable…» numa conta ativa e «Enable…» numa desativada")
    func theAccountMenuOffersThem() async throws {
        let bench = DisableBench()
        bench.store.refreshNow()
        await eventually("a consulta acaba") { bench.store.state.lastRefreshAt != nil }
        let walter = try await bench.account("walter@example.com", in: .work)
        let kim = try await bench.account("kim@example.org", in: .studio)
        let offered = ActionSlots().commands

        let active = AccountMenuOffer(bench.store.state.commands(for: walter), mode: .live(offered: offered))
        let disabled = AccountMenuOffer(bench.store.state.commands(for: kim), mode: .live(offered: offered))

        #expect(active.items.first { $0.command == .disable }.map { ($0.title, $0.isEnabled) } ?? ("", false) == ("Disable…", true))
        #expect(!active.items.contains { $0.command == .enable })
        #expect(disabled.items.first { $0.command == .enable }.map { ($0.title, $0.isEnabled) } ?? ("", false) == ("Enable…", true))
        #expect(!disabled.items.contains { $0.command == .disable })
    }

    @Test("Desativar: a confirmação, um só PATCH com `name` e `disabled`, e a prova de que só o alvo mudou")
    func disablesToTheEnd() async throws {
        let bench = DisableBench()

        let confirmation = try await bench.confirmation(.disable, on: "walter@example.com", in: .work)
        #expect(confirmation.content.title == "Disable Claude · w…@example.com in Work?")
        #expect(bench.writes.isEmpty)
        confirmation.confirm()
        let result = try await bench.result()

        let write = try #require(bench.writes.first)
        #expect(bench.writes.count == 1)
        #expect(write.method == .patch && write.path == statusPath && write.pool == .work)
        #expect(write.fields == ["name": "claude-walter@example.com", "disabled": true])
        #expect(bench.api.credential("walter@example.com", in: .work)?.disabled == true)
        #expect(result.mark == .done)
        #expect(result.title == "Disabled Claude · w…@example.com in Work")
        #expect(result.body == "Verified: Work changed. Personal and Studio did not change.")
        #expect(!result.offersTryAgain)
        #expect(bench.log.intents.first?.action == .disable)
        #expect(bench.log.outcomes == [.done])
    }

    @Test("Reativar: um só PATCH com `disabled` a falso, e a prova de que só o alvo mudou")
    func enablesToTheEnd() async throws {
        let bench = DisableBench()

        let confirmation = try await bench.confirmation(.enable, on: "kim@example.org", in: .studio)
        confirmation.confirm()
        let result = try await bench.result()

        #expect(bench.writes.count == 1)
        #expect(bench.writes.first?.path == statusPath)
        #expect(bench.writes.first?.fields == ["name": "claude-kim@example.org", "disabled": false])
        #expect(bench.api.credential("kim@example.org", in: .studio)?.disabled == false)
        #expect(result.mark == .done)
        #expect(result.title == "Enabled Claude · k…@example.org in Studio")
        #expect(result.body == "Verified: Studio changed. Personal and Work did not change.")
        #expect(bench.log.intents.first?.action == .enable)
    }

    @Test("Os passos são «Work unchanged since you confirmed», «Disabling…» e «Verifying the pools…»")
    func theSteps() async throws {
        let bench = DisableBench()
        let confirmation = try await bench.confirmation(.disable, on: "walter@example.com", in: .work)
        // A verificação fica a meio: antes de escrever só se lê o Work, por
        // isso a leitura do Personal já é a dela.
        bench.api.hold { $0.isListing && $0.pool == .personal }
        confirmation.confirm()
        var seen: ActionSteps?
        await eventually("os passos chegam à verificação") {
            guard case .steps(let steps) = bench.driver.phase, steps.steps.last?.kind == .verifying else { return false }
            seen = steps
            return true
        }
        bench.api.release()
        _ = try await bench.result()

        let steps = try #require(seen)
        #expect(steps.title == "Disable Claude · w…@example.com in Work?")
        #expect(
            steps.steps.map { ActionWording.step($0.kind) } == [
                "Work unchanged since you confirmed", "Disabling…", "Verifying the pools…",
            ])
    }

    @Test("O passo da escrita de reativar é «Enabling…»")
    func theEnablingStep() async throws {
        let bench = DisableBench()
        let confirmation = try await bench.confirmation(.enable, on: "kim@example.org", in: .studio)
        bench.api.hold { $0.method == .patch }
        confirmation.confirm()
        var seen: ActionSteps?
        await eventually("a escrita corre") {
            guard case .steps(let steps) = bench.driver.phase, case .writing = steps.steps.last?.kind else { return false }
            seen = steps
            return true
        }
        bench.api.release()
        _ = try await bench.result()

        #expect(seen?.steps.last.map { ActionWording.step($0.kind) } == "Enabling…")
    }

    @Test("«Cancel» fecha a janela sem escrever nada")
    func cancelWritesNothing() async throws {
        let bench = DisableBench()
        let confirmation = try await bench.confirmation(.disable, on: "walter@example.com", in: .work)

        bench.driver.close()
        await eventually("a janela fecha") { bench.driver.phase == nil }
        confirmation.confirm()
        await settle()

        #expect(bench.writes.isEmpty)
        #expect(bench.log.events.isEmpty)
    }

    @Test("Se o pool recusar a escrita, nada muda e o resultado di-lo")
    func aRefusedWrite() async throws {
        let bench = DisableBench()
        bench.api.nextWrites(.refuse(status: 500))
        let confirmation = try await bench.confirmation(.disable, on: "walter@example.com", in: .work)
        confirmation.confirm()
        let result = try await bench.result()

        #expect(bench.writes.count == 1)
        #expect(bench.api.credential("walter@example.com", in: .work)?.disabled == false)
        #expect(result.mark == .notDone)
        #expect(result.title == "Could not disable Claude · w…@example.com in Work")
        #expect(result.body == "Work did not confirm the change. Nothing changed.")
    }

    @Test("Se a alteração não se confirmar, o estado anterior é reposto e verificado")
    func restoresWhenTheChangeIsNotConfirmed() async throws {
        let bench = DisableBench()
        // A escrita é aplicada, mas o Personal muda durante a ação: a alteração
        // não se confirma, e repõe-se o campo que tem o valor pedido.
        bench.api.before({ $0.method == .patch }) { $0.change("ana@example.com", in: .personal) { $0.disabled = true } }
        let confirmation = try await bench.confirmation(.disable, on: "walter@example.com", in: .work)
        confirmation.confirm()
        let result = try await bench.result()

        #expect(bench.writes.map(\.fields) == [
            ["name": "claude-walter@example.com", "disabled": true],
            ["name": "claude-walter@example.com", "disabled": false],
        ])
        #expect(bench.api.credential("walter@example.com", in: .work)?.disabled == false)
        #expect(result.mark == .notDone)
        #expect(result.title == "Could not disable Claude · w…@example.com in Work")
        #expect(result.body == "Personal changed during the action. The previous state of Work was restored and verified.")
        #expect(bench.log.outcomes == [.restored])
    }

    @Test("Se repor também falhar, o resultado diz em que estado ficou a conta")
    func theRestoreFails() async throws {
        let bench = DisableBench()
        bench.api.before({ $0.method == .patch }) { api in
            api.change("ana@example.com", in: .personal) { $0.disabled = true }
            // A escrita da ação passa; a da reposição é recusada.
            api.before({ $0.method == .patch }) { $0.nextWrites(.refuse(status: 500)) }
        }
        let confirmation = try await bench.confirmation(.disable, on: "walter@example.com", in: .work)
        confirmation.confirm()
        let result = try await bench.result()

        #expect(bench.api.credential("walter@example.com", in: .work)?.disabled == true)
        #expect(result.mark == .notRestored)
        #expect(result.title == "Could not restore Claude · w…@example.com in Work")
        #expect(
            result.body
                == "Work did not confirm the change, and restoring the previous state failed. Last read: the account is disabled in Work. Studio did not change. Personal changed during the action."
        )
    }

    // MARK: - Quando a app não sabe o que ficou no pool (ADR 0021)

    @Test("Com o Work por ler depois da escrita aceite, nada se repõe e o resultado diz que não verificou")
    func theTargetIsNotReadAfterTheWrite() async throws {
        let bench = DisableBench()
        bench.api.silenceWorkAfterTheWrite()
        let confirmation = try await bench.confirmation(.disable, on: "walter@example.com", in: .work)
        confirmation.confirm()
        let result = try await bench.result()

        #expect(bench.writes.count == 1)
        #expect(bench.api.credential("walter@example.com", in: .work)?.disabled == true)
        #expect(result.mark == .notDone)
        #expect(result.title == "Could not verify Claude · w…@example.com in Work")
        #expect(result.body == "Work accepted the change and did not answer afterwards: not verified. Nothing was restored.")
        #expect(!result.body.contains("Last read"))
        #expect(bench.log.outcomes == [.notVerified])
    }

    @Test("Com a escrita e a leitura depois dela sem resposta, o resultado diz que o Work não respondeu a nenhuma")
    func neitherTheWriteNorTheReadAnswered() async throws {
        let bench = DisableBench()
        bench.api.nextWrites(.applyWithoutAnswer)
        bench.api.silenceWorkAfterTheWrite()
        let confirmation = try await bench.confirmation(.disable, on: "walter@example.com", in: .work)
        confirmation.confirm()
        let result = try await bench.result()

        #expect(bench.writes.count == 1)
        #expect(result.title == "Could not verify Claude · w…@example.com in Work")
        #expect(result.body == "Work did not answer the change or the read after it: not verified. Nothing was restored.")
        #expect(bench.log.outcomes == [.notVerified])
    }

    @Test("Uma escrita sem resposta com a conta como estava: o resultado diz a última leitura e que ainda pode mudar")
    func aWriteWithoutAnAnswer() async throws {
        let bench = DisableBench()
        bench.api.nextWrites(.dropWithoutAnswer)
        let confirmation = try await bench.confirmation(.disable, on: "walter@example.com", in: .work)
        confirmation.confirm()
        let result = try await bench.result()

        #expect(bench.writes.count == 1)
        #expect(result.mark == .notDone)
        #expect(result.title == "Could not disable Claude · w…@example.com in Work")
        #expect(
            result.body
                == "Work did not answer the change. Last read: the account is active. The change may still be applied.")
    }

    @Test("Uma escrita aceite com a conta como antes: «Work did not confirm the change. Nothing changed.»")
    func anAcceptedWriteWithThePoolAsBefore() async throws {
        let bench = DisableBench()
        bench.api.nextWrites(.acceptWithoutApplying)
        let confirmation = try await bench.confirmation(.disable, on: "walter@example.com", in: .work)
        confirmation.confirm()
        let result = try await bench.result()

        #expect(bench.writes.count == 1)
        #expect(result.mark == .notDone)
        #expect(result.title == "Could not disable Claude · w…@example.com in Work")
        #expect(result.body == "Work did not confirm the change. Nothing changed.")
    }

    @Test("Uma conta desativada oferece só reativar, mesmo com o token expirado; reativada, oferece reautenticar")
    func aDisabledAccountWithAnExpiredToken() async throws {
        let bench = DisableBench([
            .personal: [DisableBench.credential("ana@example.com")],
            .work: [DisableBench.credential("walter@example.com")],
            .studio: [DisableBench.credential("kim@example.org", disabled: true, tokenExpired: true)],
        ])
        let account = try await bench.account("kim@example.org", in: .studio)
        #expect(account.state == .disabled)
        bench.store.refreshNow()
        await eventually("a consulta acaba") { bench.store.state.pools[.studio]?.lastReading != nil }
        #expect(bench.store.state.commands(for: account).commands.map(\.command) == [.enable])

        let confirmation = try await bench.confirmation(.enable, on: "kim@example.org", in: .studio)
        #expect(confirmation.content.title == "Enable Claude · k…@example.org in Studio?")
        confirmation.confirm()
        #expect(try await bench.result().mark == .done)

        let enabled = try #require(
            bench.store.state.pools[.studio]?.lastReading?.accounts.first { $0.credentialName == account.credentialName })
        #expect(enabled.state == .tokenExpired)
        #expect(bench.store.state.commands(for: enabled).commands.map(\.command) == [.reauthenticate, .disable])
    }

    @Test("A confirmação vale só para essa alteração: uma resposta tardia não escreve, e a seguinte pede outra")
    func aConfirmationHoldsForOneChange() async throws {
        let bench = DisableBench()
        let first = try await bench.confirmation(.disable, on: "walter@example.com", in: .work)
        first.confirm()
        _ = try await bench.result()
        bench.driver.close()
        await eventually("a janela fecha") { bench.driver.phase == nil }

        // Reativar a mesma conta pede uma confirmação nova; a anterior já não responde.
        let second = try await bench.confirmation(.enable, on: "walter@example.com", in: .work)
        #expect(second !== first)
        first.confirm()
        await settle()
        #expect(bench.writes.count == 1)
        second.cancel()
        await eventually("a janela fecha") { bench.driver.phase == nil }
        #expect(bench.writes.count == 1)
    }

    @Test("Quando o pool mudou desde a confirmação, «Review» mostra uma confirmação nova, e só ela aplica")
    func reviewAsksForANewConfirmation() async throws {
        let bench = DisableBench()
        let first = try await bench.confirmation(.disable, on: "walter@example.com", in: .work)
        // Entre a confirmação e a escrita, a Dora deixa de poder servir.
        bench.api.change("dora@example.org", in: .work) { $0.tokenExpired = true }
        first.confirm()
        await eventually("a recusa aparece") {
            if case .changed = bench.driver.phase { true } else { false }
        }
        #expect(bench.writes.isEmpty)
        bench.driver.review()

        let second = try await bench.nextConfirmation(after: first)
        #expect(
            second.content.impact
                == "Claude · d…@example.org cannot serve (Token expired). Personal and Studio are not affected.")
        #expect(second.content.warning == "No Claude account will be able to serve in Work. Claude requests to Work will fail.")
        first.confirm()
        await settle()
        #expect(bench.writes.isEmpty)
        second.confirm()
        #expect(try await bench.result().mark == .done)
        #expect(bench.writes.count == 1)
    }

    @Test("Se a conta já estiver desativada no gesto de «Disable…», a janela diz «Nothing to disable» e não escreve")
    func theAccountWasDisabledMeanwhile() async throws {
        let bench = DisableBench()
        let account = try await bench.account("walter@example.com", in: .work)
        bench.api.change("walter@example.com", in: .work) { $0.disabled = true }

        bench.driver.start(.disable, on: account)
        let result = try await bench.result()

        #expect(result.title == "Nothing to disable")
        #expect(result.body == "Claude · w…@example.com in Work is already disabled. Nothing changed.")
        #expect(result.mark == .notDone)
        #expect(!result.offersTryAgain)
        #expect(bench.writes.isEmpty)
        #expect(bench.log.events.isEmpty)
    }

    @Test("Se a conta já estiver ativa no gesto de «Enable…», a janela diz «Nothing to enable» e não escreve")
    func theAccountWasEnabledMeanwhile() async throws {
        let bench = DisableBench()
        let account = try await bench.account("kim@example.org", in: .studio)
        bench.api.change("kim@example.org", in: .studio) { $0.disabled = false }

        bench.driver.start(.enable, on: account)
        let result = try await bench.result()

        #expect(result.title == "Nothing to enable")
        #expect(result.body == "Claude · k…@example.org in Studio is already enabled. Nothing changed.")
        #expect(result.mark == .notDone)
        #expect(!result.offersTryAgain)
        #expect(bench.writes.isEmpty)
        #expect(bench.log.events.isEmpty)
    }

    @Test("Se, depois de «Review», a conta já estiver desativada, a janela diz «Nothing to disable» e não escreve")
    func disabledMeanwhileBeforeTheReview() async throws {
        let bench = DisableBench()
        let confirmation = try await bench.confirmation(.disable, on: "walter@example.com", in: .work)
        bench.api.change("walter@example.com", in: .work) { $0.disabled = true }
        confirmation.confirm()
        await eventually("a recusa aparece") {
            if case .changed = bench.driver.phase { true } else { false }
        }
        bench.driver.review()
        let result = try await bench.result()

        #expect(result.title == "Nothing to disable")
        #expect(result.body == "Claude · w…@example.com in Work is already disabled. Nothing changed.")
        #expect(result.mark == .notDone)
        #expect(!result.offersTryAgain)
        #expect(bench.writes.isEmpty)
        #expect(bench.log.events.isEmpty)
    }

    @Test("Se, depois de «Review», a conta já estiver ativa, a janela diz «Nothing to enable» e não escreve")
    func enabledMeanwhileBeforeTheReview() async throws {
        let bench = DisableBench()
        let confirmation = try await bench.confirmation(.enable, on: "kim@example.org", in: .studio)
        bench.api.change("kim@example.org", in: .studio) { $0.disabled = false }
        confirmation.confirm()
        await eventually("a recusa aparece") {
            if case .changed = bench.driver.phase { true } else { false }
        }
        bench.driver.review()
        let result = try await bench.result()

        #expect(result.title == "Nothing to enable")
        #expect(result.body == "Claude · k…@example.org in Studio is already enabled. Nothing changed.")
        #expect(result.mark == .notDone)
        #expect(!result.offersTryAgain)
        #expect(bench.writes.isEmpty)
        #expect(bench.log.events.isEmpty)
    }
}

extension ManagementAPIFake {
    /// A primeira escrita é aceite e aplicada, e o Work não responde à leitura
    /// que se lhe segue: a verificação fica sem o pool alvo. Os pedidos
    /// seguintes encontram-no assim até o teste o voltar a ligar.
    fileprivate func silenceWorkAfterTheWrite() {
        before({ $0.method == .patch }) { api in
            api.before({ $0.isListing && $0.pool == .work }) { $0.setUnreachable(.work) }
        }
    }
}
