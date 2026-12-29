import Foundation
import Testing

@testable import CPAQuotasKit

// O alvo do início de sessão: o browser só abre quando o pool confirma a conta.

@MainActor
@Suite("Reautenticar: o alvo do início de sessão")
struct SignInTargetTests {
    @Test("Com o alvo confirmado, o browser abre sozinho no endereço que o pool deu")
    func aConfirmedTargetOpensTheBrowser() async throws {
        let bench = ReauthenticateBench()

        #expect(try await bench.start())
        await bench.browserOpened()

        let authURL = try #require(bench.api.actionRequests.first)
        #expect(authURL.method == .get)
        #expect(authURL.path == "/v8/management/oauth/auth-url")
        #expect(authURL.pool == .work)
        #expect(authURL.query.first { $0.name == "provider" }?.value == "codex")
        #expect(authURL.query.first { $0.name == "name" }?.value == "codex-rita@example.org")
        #expect(bench.browser.openedURLs.first?.host() == "sign-in.example.com")
        let model = try #require(bench.model)
        #expect(
            model.steps.map(\.text) == [
                "Work confirmed the account", "Browser opened", "Waiting for sign-in… 5:00 left",
            ])
        #expect(model.steps.map(\.isDone) == [true, true, false])
    }
}

@MainActor
@Suite("Reautenticar: antes de abrir o browser")
struct BeforeTheBrowserTests {
    @Test("Sem o alvo confirmado, a sessão é cancelada, o browser não abre e a janela diz que o pool não confirmou")
    func anUnconfirmedTargetCancelsTheSession() async throws {
        let bench = ReauthenticateBench()
        bench.api.setConfirmsTarget(false)

        try await bench.start()
        await bench.end()

        #expect(bench.browser.openedURLs.isEmpty)
        #expect(bench.signInPaths == ["GET /v8/management/oauth/auth-url", "DELETE /v8/management/oauth/session"])
        #expect(bench.api.cancelledSessions == ["fake-state-1"])
        let result = try #require(bench.result)
        #expect(result.title == "Reauthenticate is unavailable in Work")
        #expect(
            result.body
                == "Work did not confirm the account for this sign-in. Requires CLIProxyAPI 8.0.48 or later for Codex. The browser was not opened. Nothing changed."
        )
        #expect(result.mark == .notDone)
        #expect(!result.offersTryAgain)
        #expect(bench.log.intents.map { $0.outcome?.result } == [.notConfirmed])
    }

    @Test("Um `target_auth_id` de outra conta não abre o browser: a sessão é cancelada")
    func anotherTargetDoesNotOpenTheBrowser() async throws {
        let bench = ReauthenticateBench(
            rewrite: rewritingSignInAddress { state in
                #"{"status": "ok", "url": "https://sign-in.example.com/authorize?state=\#(state)", "state": "\#(state)", "target_auth_id": "id-claude-dora@example.org"}"#
            })

        try await bench.start()
        await bench.end()

        #expect(bench.browser.openedURLs.isEmpty)
        #expect(bench.api.cancelledSessions == ["fake-state-1"])
        #expect(bench.result?.title == "Reauthenticate is unavailable in Work")
    }

    @Test(
        "Um endereço que não se pode abrir, com o alvo confirmado, é uma falha: a sessão é cancelada e o browser não abre",
        arguments: ["file:///etc/hosts", "not a url"])
    func anUnusableAddressIsAFailure(address: String) async throws {
        let bench = ReauthenticateBench(
            rewrite: rewritingSignInAddress { state in
                #"{"status": "ok", "url": "\#(address)", "state": "\#(state)", "target_auth_id": "id-codex-rita@example.org"}"#
            })

        try await bench.start()
        await bench.end()

        #expect(bench.browser.openedURLs.isEmpty)
        #expect(bench.api.cancelledSessions == ["fake-state-1"])
        #expect(bench.result?.title == "Could not reauthenticate Codex · r…@example.org in Work")
        #expect(bench.log.intents.map { $0.outcome?.result } == [.failed])
    }

    @Test("Uma conta Claude sem o alvo confirmado diz a versão mínima do Claude")
    func anUnconfirmedClaudeTargetNamesItsVersion() async throws {
        let bench = ReauthenticateBench()
        bench.api.setConfirmsTarget(false)

        try await bench.start("walter@example.com")
        await bench.end()

        #expect(
            bench.result?.body
                == "Work did not confirm the account for this sign-in. Requires CLIProxyAPI 8.0.53 or later for Claude. The browser was not opened. Nothing changed."
        )
    }

    @Test("Antes de começar, a janela diz a conta, o provider e o pool, sem outra confirmação")
    func theWindowShowsTheAccountBeforeStarting() async throws {
        let bench = ReauthenticateBench()
        bench.api.hold { $0.path == "/v8/management/oauth/auth-url" }

        try await bench.start()
        await eventually("a janela mostra a conta") { bench.model != nil }

        let model = try #require(bench.model)
        #expect(ReauthenticateWording.title(model.account) == "Reauthenticate Codex · r…@example.org in Work")
        #expect(
            ReauthenticateWording.signInAs(model.account)
                == "Sign in as r…@example.org in the browser. Work accepts only this account.")
        #expect(model.steps.isEmpty)
        #expect(model.canCancel)
        #expect(bench.browser.openedURLs.isEmpty)
        bench.api.release()
        await bench.browserOpened()
    }

    @Test("Se, no gesto, a conta já não for uma conta a reautenticar, a janela di-lo e não começa")
    func nothingToReauthenticate() async throws {
        let bench = ReauthenticateBench()
        let account = try await bench.account()
        bench.api.change("rita@example.org", in: .work) { $0.tokenExpired = false }

        bench.driver.start(.reauthenticate, on: account)
        await bench.end()

        let result = try #require(bench.result)
        #expect(result.title == "Nothing to reauthenticate")
        #expect(result.body == "Codex · r…@example.org in Work no longer needs it. Nothing changed.")
        #expect(!result.offersTryAgain)
        #expect(bench.api.actionRequests.isEmpty)
        #expect(bench.browser.openedURLs.isEmpty)
        #expect(bench.log.events.isEmpty)
    }

    @Test("Se, no gesto, a conta foi desativada, a janela diz que já não precisa, sem dar a causa")
    func nothingToReauthenticateOnADisabledAccount() async throws {
        let bench = ReauthenticateBench()
        let account = try await bench.account()
        bench.api.change("rita@example.org", in: .work) { $0.disabled = true }

        bench.driver.start(.reauthenticate, on: account)
        await bench.end()

        let result = try #require(bench.result)
        #expect(result.title == "Nothing to reauthenticate")
        #expect(result.body == "Codex · r…@example.org in Work no longer needs it. Nothing changed.")
        #expect(bench.api.actionRequests.isEmpty)
        #expect(bench.browser.openedURLs.isEmpty)
        #expect(bench.log.events.isEmpty)
    }

    @Test("Num pool abaixo da versão mínima do provider, o comando aparece apagado com a razão, e o gesto não pede nada")
    func belowTheMinimumVersion() async throws {
        let bench = ReauthenticateBench()
        bench.api.setVersion("8.0.50", of: .work)
        await bench.store.refreshForAction()
        let claude = try #require(bench.store.state.pools[.work]?.lastReading?.accounts.first { $0.provider == .claude })
        let codex = try #require(bench.store.state.pools[.work]?.lastReading?.accounts.first { $0.provider == .codex })

        let claudeOffer = AccountMenuOffer(
            bench.store.state.commands(for: claude), mode: .live(offered: bench.driver.commands))
        let codexOffer = AccountMenuOffer(
            bench.store.state.commands(for: codex), mode: .live(offered: bench.driver.commands))

        let reauthenticate = try #require(claudeOffer.items.first)
        #expect(reauthenticate.title == "Reauthenticate…")
        #expect(!reauthenticate.isEnabled)
        #expect(reauthenticate.reason == "Requires CLIProxyAPI 8.0.53 in Work")
        // A indisponibilidade é por provider: no Codex, a 8.0.50 chega.
        #expect(codexOffer.items.first?.isEnabled == true)

        bench.driver.start(.reauthenticate, on: claude)
        await bench.end()
        #expect(bench.api.actionRequests.isEmpty)
        #expect(bench.browser.openedURLs.isEmpty)
    }

    @Test("«Reauthenticate…» oferece-se numa conta a reautenticar e não nos outros estados", arguments: [
        (FakeCredential("rita@example.org", provider: "codex", tokenExpired: true), true),
        (FakeCredential("rita@example.org", provider: "codex"), false),
        (FakeCredential("rita@example.org", provider: "codex", disabled: true, tokenExpired: true), false),
    ])
    func offeredOnlyOnAnAccountAwaitingReauthentication(credential: FakeCredential, offered: Bool) async throws {
        let bench = ReauthenticateBench([.work: [credential]])
        await bench.store.refreshForAction()
        let account = try #require(bench.store.state.pools[.work]?.lastReading?.accounts.first)

        let offer = AccountMenuOffer(bench.store.state.commands(for: account), mode: .live(offered: bench.driver.commands))

        #expect(offer.items.contains { $0.command == .reauthenticate } == offered)
    }

    @Test("Sem quem abra o browser, o lugar não conduz nenhum comando")
    func withoutABrowserNothingIsOffered() {
        #expect(ReauthenticateSlot().commands.isEmpty)
        #expect(ReauthenticateSlot(browser: FakeBrowser()).commands == [.reauthenticate])
    }
}
