import Foundation
import Testing

@testable import CPAQuotasKit

// A espera do início de sessão: o retorno do browser, a porta ocupada, o tempo
// e o abandono. A escuta e o browser são falsos: nenhuma porta se abre.

private let callbackPath = "/v8/management/oauth/callback"
private let statusPath = "/v8/management/oauth/status"
private let sessionPath = "/v8/management/oauth/session"

@MainActor
@Suite("Reautenticar: a espera do início de sessão")
struct SignInWaitTests {
    @Test("Com o `state` certo, a app entrega o endereço completo ao pool e a conta fica reautenticada")
    func theRightStateIsDelivered() async throws {
        let bench = ReauthenticateBench()
        bench.renewTokenOnSignIn()
        try await bench.start()
        await bench.browserOpened()
        #expect(bench.listener.listenedPorts == [1455])

        let returned = bench.returnURL(state: bench.sessionState)
        bench.listener.browserReturns(to: returned)
        await bench.end()

        let callback = try #require(bench.api.actionRequests.first { $0.path == callbackPath })
        #expect(callback.method == .post)
        #expect(callback.pool == .work)
        #expect(callback.fields == ["provider": "codex", "redirect_url": returned.absoluteString])
        #expect(bench.api.actionRequests.contains { $0.path == statusPath })
        let result = try #require(bench.result)
        #expect(result.mark == .done)
        #expect(result.title == "Reauthenticated Codex · r…@example.org in Work")
        #expect(
            result.body
                == "Verified: the account can serve again, with the same priority. Personal and Studio did not change."
        )
        #expect(!result.offersTryAgain)
        #expect(bench.listener.stoppedPorts == [1455])
    }

    @Test("Uma conta Claude escuta na porta 54545")
    func claudeListensOnItsPort() async throws {
        let bench = ReauthenticateBench()
        try await bench.start("walter@example.com")
        await bench.browserOpened()

        #expect(bench.listener.listenedPorts == [54545])
        bench.model?.cancel()
        await eventually("a janela fecha") { bench.driver.phase == nil }
    }

    @Test("Um retorno com outro `state` não se entrega, e a espera continua")
    func aWrongStateIsNotDelivered() async throws {
        let bench = ReauthenticateBench()
        bench.renewTokenOnSignIn()
        try await bench.start()
        await bench.browserOpened()

        bench.listener.browserReturns(to: bench.returnURL(state: "another-state"))
        await settle()
        #expect(!bench.api.actionRequests.contains { $0.path == callbackPath })
        #expect(bench.model != nil)

        bench.listener.browserReturns(to: bench.returnURL(state: bench.sessionState))
        await bench.end()
        #expect(bench.api.actionRequests.count { $0.path == callbackPath } == 1)
        #expect(bench.result?.mark == .done)
    }

    @Test("Com a porta ocupada, a janela pede o endereço colado, e «Continue» entrega-o")
    func anOccupiedPortAsksForThePastedAddress() async throws {
        let listener = FakeLoopbackListener()
        listener.occupy(1455)
        let bench = ReauthenticateBench(listener: listener)
        bench.renewTokenOnSignIn()
        try await bench.start()
        await bench.browserOpened()

        let model = try #require(bench.model)
        #expect(model.occupiedPort == 1455)
        #expect(
            ReauthenticateWording.portInUse(1455)
                == "Port 1455 is in use, so the browser cannot return here. After signing in, copy the address from the browser's address bar and paste it below."
        )
        #expect(!model.canContinue)

        // Um endereço de outra sessão não se entrega.
        model.pastedAddress = bench.returnURL(state: "another-state").absoluteString
        #expect(!model.canContinue)
        model.continueWithPastedAddress()
        await settle()
        #expect(!bench.api.actionRequests.contains { $0.path == callbackPath })

        let returned = bench.returnURL(state: bench.sessionState)
        model.pastedAddress = "  \(returned.absoluteString)\n"
        #expect(model.canContinue)
        model.continueWithPastedAddress()
        await bench.end()

        #expect(bench.api.actionRequests.first { $0.path == callbackPath }?.fields?["redirect_url"] == AnyHashable(returned.absoluteString))
        #expect(bench.result?.mark == .done)
    }

    @Test("Com o campo à vista e texto colado, Return carrega em «Continue»; sem texto, «Cancel» é o predefinido")
    func returnContinuesWithAPastedAddress() async throws {
        let listener = FakeLoopbackListener()
        listener.occupy(1455)
        let bench = ReauthenticateBench(listener: listener)
        try await bench.start()
        await bench.browserOpened()
        let model = try #require(bench.model)

        #expect(!model.continueIsDefault)
        model.pastedAddress = "  \n"
        #expect(!model.continueIsDefault)
        model.pastedAddress = bench.returnURL(state: bench.sessionState).absoluteString
        #expect(model.continueIsDefault)
        model.pastedAddress = ""
        #expect(!model.continueIsDefault)

        model.cancel()
        await eventually("a janela fecha") { bench.driver.phase == nil }
    }

    @Test("Sem o campo à vista, «Cancel» é o predefinido, mesmo com texto no campo")
    func cancelIsTheDefaultWithoutTheField() async throws {
        let bench = ReauthenticateBench()
        try await bench.start()
        await bench.browserOpened()
        let model = try #require(bench.model)

        model.pastedAddress = bench.returnURL(state: bench.sessionState).absoluteString
        #expect(model.occupiedPort == nil)
        #expect(!model.continueIsDefault)

        model.cancel()
        await eventually("a janela fecha") { bench.driver.phase == nil }
    }

    @Test("A espera mostra o tempo que falta dos 5 minutos")
    func theWaitCountsDown() async throws {
        let bench = ReauthenticateBench()
        try await bench.start()
        await bench.browserOpened()

        await bench.advance(seconds: 8)

        #expect(bench.model?.steps.last?.text == "Waiting for sign-in… 4:52 left")
        // A app pergunta ao pool pelo estado enquanto espera.
        #expect(bench.api.actionRequests.count { $0.path == statusPath } == 4)
        bench.model?.cancel()
        await eventually("a janela fecha") { bench.driver.phase == nil }
    }

    @Test("Sem início de sessão em 5 minutos, a sessão é cancelada e a janela diz que o tempo se esgotou")
    func theSignInTimesOut() async throws {
        let bench = ReauthenticateBench()
        try await bench.start()
        await bench.browserOpened()

        await eventually("a espera dorme") { bench.clock.sleeperCount > 0 }
        bench.clock.advance(by: 300)
        await bench.end()

        let result = try #require(bench.result)
        #expect(result.title == "Sign-in timed out")
        #expect(result.body == "No sign-in arrived in 5 minutes. The account is as it was.")
        #expect(result.offersTryAgain)
        #expect(bench.signInPaths.last == "DELETE \(sessionPath)")
        #expect(bench.api.cancelledSessions == [bench.sessionState])
        #expect(bench.listener.stoppedPorts == [1455])
        #expect(bench.log.intents.map { $0.outcome?.result } == [.timedOut])
        // Nenhum pedido sai depois do fim.
        let requests = bench.api.requests.count
        bench.clock.advance(by: 10)
        await settle()
        #expect(bench.api.requests.count == requests)
    }

    @Test("«Cancel» abandona, cancela a sessão no pool e fecha a janela", arguments: [false, true])
    func cancelAbandonsTheSession(byClosingTheWindow: Bool) async throws {
        let bench = ReauthenticateBench()
        try await bench.start()
        await bench.browserOpened()

        if byClosingTheWindow { bench.driver.close() } else { bench.model?.cancel() }
        await eventually("a janela fecha") { bench.driver.phase == nil }

        #expect(bench.signInPaths.last == "DELETE \(sessionPath)")
        #expect(bench.api.cancelledSessions == [bench.sessionState])
        #expect(bench.listener.stoppedPorts == [1455])
        #expect(!bench.api.actionRequests.contains { $0.path == callbackPath })
        #expect(bench.log.intents.map { $0.outcome?.result } == [.cancelled])
    }

    @Test("«Cancel» antes de o pool confirmar a conta cancela a sessão e o browser não abre")
    func cancelBeforeTheBrowserOpens() async throws {
        let bench = ReauthenticateBench()
        bench.api.hold { $0.path == "/v8/management/oauth/auth-url" }
        try await bench.start()
        await eventually("a janela mostra a conta") { bench.model != nil }

        bench.model?.cancel()
        bench.api.release()
        await eventually("a janela fecha") { bench.driver.phase == nil }

        #expect(bench.browser.openedURLs.isEmpty)
        #expect(bench.api.cancelledSessions == ["fake-state-1"])
        #expect(bench.listener.listenedPorts.isEmpty)
    }
}
