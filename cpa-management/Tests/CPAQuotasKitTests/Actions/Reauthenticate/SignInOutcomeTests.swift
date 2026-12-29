import Foundation
import Testing

@testable import CPAQuotasKit

// Os desfechos de um início de sessão: a recusa de identidade, com e sem
// releitura do pool, a falha genérica, «Try Again» e o registo de alterações.

private let callbackPath = "/v8/management/oauth/callback"

@MainActor
@Suite("Reautenticar: os desfechos")
struct SignInOutcomeTests {
    /// O gesto, o browser e o retorno com o `state` certo, até ao fim.
    private func signIn(_ bench: ReauthenticateBench) async throws {
        try await bench.start()
        await bench.browserOpened()
        bench.listener.browserReturns(to: bench.returnURL(state: bench.sessionState))
        await bench.end()
    }

    @Test("Numa recusa de identidade, a app volta a ler o pool e só então diz que nada mudou, sem dizer quem entrou")
    func aWrongAccountAfterReadingThePool() async throws {
        let bench = ReauthenticateBench()
        bench.api.setSignIn(.anotherAccount)
        try await bench.start()
        await bench.browserOpened()
        let readsBefore = bench.api.listingReads(of: .work)

        bench.listener.browserReturns(to: bench.returnURL(state: bench.sessionState))
        await bench.end()

        #expect(bench.api.listingReads(of: .work) == readsBefore + 1)
        let result = try #require(bench.result)
        #expect(result.mark == .notDone)
        #expect(result.title == "Wrong account")
        #expect(result.body == "Expected Codex · r…@example.org in Work. Another account signed in. Nothing changed.")
        #expect(result.offersTryAgain)
        #expect(bench.log.intents.map { $0.outcome?.result } == [.identityRefused])
    }

    @Test("Numa recusa de identidade sem conseguir ler o pool, a janela diz que ficou por verificar")
    func aWrongAccountWithoutReadingThePool() async throws {
        let bench = ReauthenticateBench()
        bench.api.setSignIn(.anotherAccount)
        try await bench.start()
        await bench.browserOpened()
        // A leitura seguinte do Work é a de depois do início de sessão.
        bench.api.before({ $0.isListing && $0.pool == .work }) { $0.setUnreachable(.work) }

        bench.listener.browserReturns(to: bench.returnURL(state: bench.sessionState))
        await bench.end()

        #expect(
            bench.result?.body
                == "Expected Codex · r…@example.org in Work. Another account signed in. Work was not read afterwards: not verified that nothing changed."
        )
        #expect(bench.result?.offersTryAgain == true)
    }

    @Test("Depois de uma recusa de identidade, a conta continua a reautenticar e a ação continua a oferecer-se")
    func aWrongAccountKeepsTheActionOffered() async throws {
        let bench = ReauthenticateBench()
        bench.api.setSignIn(.anotherAccount)
        try await signIn(bench)

        let account = try #require(bench.store.state.pools[.work]?.lastReading?.accounts.first { $0.provider == .codex })
        #expect(account.state == .tokenExpired)
        let offer = AccountMenuOffer(bench.store.state.commands(for: account), mode: .live(offered: bench.driver.commands))
        #expect(offer.items.first { $0.command == .reauthenticate }?.isEnabled == true)

        // Sem limite de tentativas: «Try Again» recomeça do princípio.
        bench.driver.tryAgain()
        await eventually("o browser abre outra vez") { bench.browser.openedURLs.count == 2 }
        #expect(bench.model != nil)
    }

    @Test("Se outro pool mudou durante a ação, o resultado não leva o visto e di-lo")
    func anotherPoolChangedDuringTheAction() async throws {
        let bench = ReauthenticateBench()
        bench.renewTokenOnSignIn()
        bench.api.before({ $0.path == "/v8/management/oauth/status" }) { api in
            api.change("ana@example.com", in: .personal) { $0.priority = 9 }
        }

        try await signIn(bench)

        let result = try #require(bench.result)
        #expect(result.mark == .notDone)
        #expect(result.title == "Reauthenticated Codex · r…@example.org in Work")
        #expect(
            result.body
                == "Verified: the account can serve again, with the same priority. Studio did not change. Personal changed during the action."
        )
    }

    @Test("Com o início de sessão aceite e a conta ainda a reautenticar na releitura, não diz que pode servir")
    func signedInButStillAwaitingReauthentication() async throws {
        let bench = ReauthenticateBench()

        try await signIn(bench)

        let result = try #require(bench.result)
        #expect(result.mark == .notDone)
        #expect(result.title == "Reauthenticated Codex · r…@example.org in Work")
        #expect(
            result.body
                == "Last read: Token expired in Work. Personal and Studio did not change.")
        #expect(bench.log.intents.map { $0.outcome?.result } == [.done])
    }

    @Test("Com o início de sessão aceite e o Work por ler depois, a janela diz que ficou por verificar")
    func signedInWithoutReadingThePool() async throws {
        let bench = ReauthenticateBench()
        bench.renewTokenOnSignIn()
        try await bench.start()
        await bench.browserOpened()
        bench.api.before({ $0.isListing && $0.pool == .work }) { $0.setUnreachable(.work) }

        bench.listener.browserReturns(to: bench.returnURL(state: bench.sessionState))
        await bench.end()

        let result = try #require(bench.result)
        #expect(result.mark == .notDone)
        #expect(result.title == "Reauthenticated Codex · r…@example.org in Work")
        #expect(result.body == "Work was not read: not verified there. Personal and Studio did not change.")
    }

    @Test("Com o início de sessão aceite e a prioridade mudada no Work, a janela di-lo sem o visto")
    func signedInWithTheTargetPoolChanged() async throws {
        let bench = ReauthenticateBench()
        bench.renewTokenOnSignIn()
        bench.api.before({ $0.path == "/v8/management/oauth/status" }) { api in
            api.change("rita@example.org", in: .work) { $0.priority = 7 }
        }

        try await signIn(bench)

        let result = try #require(bench.result)
        #expect(result.mark == .notDone)
        #expect(result.body == "Work changed during the action. Personal and Studio did not change.")
    }

    @Test("Numa recusa de identidade com o Work mudado na releitura, a janela não diz que nada mudou")
    func aWrongAccountWithTheTargetPoolChanged() async throws {
        let bench = ReauthenticateBench()
        bench.api.setSignIn(.anotherAccount)
        bench.api.before({ $0.path == "/v8/management/oauth/status" }) { api in
            api.change("dora@example.org", in: .work) { $0.disabled = true }
        }

        try await signIn(bench)

        #expect(
            bench.result?.body
                == "Expected Codex · r…@example.org in Work. Another account signed in. Work changed during the action.")
    }

    @Test("A verificação conta com a conta e o pool alvo como a releitura os deu")
    func verifyUpdatesTheRunFromTheReread() async throws {
        let bench = ReauthenticateBench()
        bench.api.hold { $0.path == "/v8/management/oauth/auth-url" }
        try await bench.start()
        await eventually("a janela mostra a conta") { bench.model != nil }
        // O lugar recebe a ação em curso pelo modelo: a conta é a do gesto.
        #expect(bench.model?.account.state == .tokenExpired)
        bench.api.release()
        await bench.browserOpened()
        bench.renewTokenOnSignIn()
        bench.api.change("dora@example.org", in: .work) { $0.priority = 5 }

        bench.listener.browserReturns(to: bench.returnURL(state: bench.sessionState))
        await bench.end()

        // A releitura viu a dora mudar: o alvo mudou, e a conta já está ativa.
        let result = try #require(bench.result)
        #expect(result.body == "Work changed during the action. Personal and Studio did not change.")
        let store = try #require(bench.store.state.pools[.work]?.lastReading)
        #expect(store.accounts.first { $0.provider == .codex }?.state == .active)
    }

    @Test("«Cancel» enquanto o pool responde fecha a janela, mesmo que ele não confirme a conta")
    func cancelWhileThePoolAnswers() async throws {
        let bench = ReauthenticateBench()
        bench.api.setConfirmsTarget(false)
        bench.api.hold { $0.path == "/v8/management/oauth/auth-url" }
        try await bench.start()
        await eventually("a janela mostra a conta") { bench.model != nil }

        bench.model?.cancel()
        bench.api.release()
        await eventually("a janela fecha") { bench.driver.phase == nil }

        #expect(bench.api.cancelledSessions == ["fake-state-1"])
        #expect(bench.log.intents.map { $0.outcome?.result } == [.cancelled])
    }

    @Test("Uma falha do pool no pedido do endereço diz que não foi possível reautenticar, com «Try Again»")
    func aFailureAtTheSignInAddress() async throws {
        let bench = ReauthenticateBench()
        // O pool deixa de ter a conta: responde 404 ao pedido do endereço.
        bench.api.before({ $0.path == "/v8/management/oauth/auth-url" }) { $0.remove("rita@example.org", from: .work) }

        try await bench.start()
        await bench.end()

        let result = try #require(bench.result)
        #expect(result.mark == .notDone)
        #expect(result.title == "Could not reauthenticate Codex · r…@example.org in Work")
        #expect(result.body == "Work reported an error during sign-in. The account is as it was.")
        #expect(result.offersTryAgain)
        #expect(bench.browser.openedURLs.isEmpty)
        #expect(bench.log.intents.map { $0.outcome?.result } == [.failed])
    }

    @Test("Um retorno que o pool recusa diz que não foi possível reautenticar, e a escuta para")
    func aRefusedCallback() async throws {
        let bench = ReauthenticateBench()
        try await bench.start()
        await bench.browserOpened()
        // O pool esqueceu a sessão: recusa o retorno.
        let state = try #require(bench.sessionState)
        _ = try await bench.api.send(
            ManagementRequest(
                pool: .work, method: .delete, path: "/v8/management/oauth/session",
                query: [URLQueryItem(name: "state", value: state)],
                headers: ["Authorization": "Bearer fake-key-work"], timeout: 5))

        bench.listener.browserReturns(to: bench.returnURL(state: state))
        await bench.end()

        #expect(bench.result?.title == "Could not reauthenticate Codex · r…@example.org in Work")
        #expect(bench.result?.offersTryAgain == true)
        #expect(bench.signInPaths.last == "DELETE /v8/management/oauth/session")
        #expect(bench.listener.stoppedPorts == [1455])
        #expect(bench.log.intents.map { $0.outcome?.result } == [.failed])
    }

    @Test("Um retorno sem resposta não se reenvia: a espera continua e é o estado que diz se chegou")
    func aCallbackWithoutAnswerIsNotResent() async throws {
        let bench = ReauthenticateBench()
        try await bench.start()
        await bench.browserOpened()
        bench.api.before({ $0.path == callbackPath }) { $0.setUnreachable(.work) }

        bench.listener.browserReturns(to: bench.returnURL(state: bench.sessionState))
        await eventually("o retorno é entregue") { bench.api.actionRequests.contains { $0.path == callbackPath } }
        bench.api.setUnreachable(.work, false)
        bench.listener.browserReturns(to: bench.returnURL(state: bench.sessionState))
        await bench.advance(seconds: 2)

        #expect(bench.api.actionRequests.count { $0.path == callbackPath } == 1)
        #expect(!bench.api.actionRequests.contains { $0.path == "/v8/management/oauth/session" })
        #expect(bench.model != nil)
        bench.model?.cancel()
        await eventually("a janela fecha") { bench.driver.phase == nil }
    }

    @Test("O browser que não abre é uma falha, e a sessão é cancelada")
    func aBrowserThatDoesNotOpen() async throws {
        let bench = ReauthenticateBench()
        bench.browser.failToOpen()

        try await bench.start()
        await bench.end()

        #expect(bench.result?.title == "Could not reauthenticate Codex · r…@example.org in Work")
        #expect(bench.api.cancelledSessions == ["fake-state-1"])
        #expect(bench.listener.stoppedPorts == [1455])
    }

    @Test("«Try Again» recomeça do princípio: lê os três pools e pede um endereço novo")
    func tryAgainStartsOver() async throws {
        let bench = ReauthenticateBench()
        try await bench.start()
        await bench.browserOpened()
        await eventually("a espera dorme") { bench.clock.sleeperCount > 0 }
        bench.clock.advance(by: 300)
        await bench.end()
        let readsBefore = bench.api.listingReads()

        bench.driver.tryAgain()
        await eventually("o browser abre outra vez") { bench.browser.openedURLs.count == 2 }

        #expect(bench.api.listingReads() == readsBefore + 3)
        #expect(bench.api.actionRequests.count { $0.path == "/v8/management/oauth/auth-url" } == 2)
        #expect(bench.sessionState == "fake-state-2")
    }

    @Test("Uma reautenticação regista só o desfecho, nunca uma intenção")
    func onlyTheOutcomeIsRecorded() async throws {
        let bench = ReauthenticateBench()
        try await signIn(bench)

        let entries = try bench.log.entries()
        #expect(entries.count == 1)
        let entry = try #require(entries.first)
        #expect(entry.action == .reauthenticate)
        #expect(entry.pool == .work)
        #expect(entry.provider == .codex)
        #expect(entry.outcome?.result == .done)
        #expect(!entry.isInterruptedAction)
        #expect(entry.accounts.map(\.maskedAddress) == ["r…@example.org"])
        #expect(entry.accounts.first?.before == ChangeLogFields())
        #expect(entry.accounts.first?.after == ChangeLogFields())
    }

    @Test("A espera verifica, sem «Cancel», enquanto volta a ler os três pools")
    func verifyingHasNoCancel() async throws {
        let bench = ReauthenticateBench()
        bench.renewTokenOnSignIn()
        try await bench.start()
        await bench.browserOpened()
        bench.api.hold { $0.isListing }

        bench.listener.browserReturns(to: bench.returnURL(state: bench.sessionState))
        await eventually("a janela verifica") { bench.model?.steps.last?.kind == .verifying }

        let model = try #require(bench.model)
        #expect(!model.canCancel)
        #expect(model.steps.last?.text == "Verifying the pools…")
        #expect(model.steps.dropLast().allSatisfy { $0.isDone })
        bench.driver.close()
        await settle()
        #expect(bench.model != nil)
        #expect(!bench.api.actionRequests.contains { $0.path == "/v8/management/oauth/session" })

        bench.api.release()
        await bench.end()
        #expect(bench.result?.mark == .done)
    }
}
