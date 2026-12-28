import Foundation
import Testing

@testable import CPAQuotasKit

// O botão predefinido da janela da ação, fase a fase: o que o Enter carrega.
// Numa ação com efeito é o que cancela ou fecha, nunca o que altera o CPA, com
// uma só exceção, «Continue» com o endereço colado (VW-7, ADR 0012).

private let now = Date(timeIntervalSince1970: 1_800_000_000)

private func account(_ address: String, pool: Pool = .work, state: AccountState = .active) -> Account {
    let name = "claude-\(address)"
    return Account(
        pool: pool, provider: .claude, id: CredentialID(name), credentialName: CredentialName(name),
        identityHash: AccountHash(hex: name), maskedAddress: address, state: state, priority: 1,
        modelPauses: [], windows: [])
}

private let walter = account("w…@example.com")
private let dora = account("d…@example.org")
private let work = PoolListing(pool: .work, version: nil, accounts: [walter, dora], unreadableAccountCount: 0)

private let disableEntry = ChangeLogEntry(
    id: UUID(), time: now, pool: .work, provider: .claude, action: .disable,
    accounts: [ChangeLogAccount(walter, after: ChangeLogFields(disabled: true))])

@MainActor
@Suite("O botão predefinido da janela da ação, por fase")
struct ActionButtonRoleTests {
    @Test("Enquanto a ação corre a janela não tem botões, nem predefinido")
    func noDefaultWhileTheActionRuns() {
        #expect(ActionButtonRole.defaultRole(in: .reading(.work)) == nil)
        #expect(
            ActionButtonRole.defaultRole(in: .steps(ActionSteps(title: "Disable", steps: [ActionStep(.verifying)]))) == nil)
    }

    @Test("Na confirmação de desativar e de reativar, «Cancel»")
    func cancelInTheConfirmation() {
        for command in [AccountCommand.disable, .enable] {
            let confirmation = DisableConfirmation(command, for: walter, among: [work], unreadPools: [], at: now)
            #expect(ActionButtonRole.defaultRole(in: .slot(command, DisableConfirmationModel(confirmation))) == .cancel)
        }
    }

    @Test("Na lista das prioridades, «Cancel»")
    func cancelInThePrioritiesList() {
        let list = PrioritiesList(work, provider: .claude)

        #expect(ActionButtonRole.defaultRole(in: .slot(.changePriorities, list)) == .cancel)
    }

    @Test("Ao reautenticar, «Cancel», e «Continue» só com o campo à vista e texto colado")
    func cancelWhileReauthenticatingUnlessAnAddressIsPasted() {
        let waiting = ReauthenticateModel(account: walter)
        #expect(ActionButtonRole.defaultRole(in: .slot(.reauthenticate, waiting)) == .cancel)

        let freePort = ReauthenticateModel(account: walter)
        freePort.browserOpened(secondsLeft: 300, occupiedPort: nil, isReturn: { _ in true })
        freePort.pastedAddress = "http://127.0.0.1:1455/auth/callback?code=x"
        #expect(ActionButtonRole.defaultRole(in: .slot(.reauthenticate, freePort)) == .cancel)

        let occupied = ReauthenticateModel(account: walter)
        occupied.browserOpened(secondsLeft: 300, occupiedPort: 1455, isReturn: { _ in true })
        occupied.pastedAddress = "   "
        #expect(ActionButtonRole.defaultRole(in: .slot(.reauthenticate, occupied)) == .cancel)
        occupied.pastedAddress = "http://127.0.0.1:1455/auth/callback?code=x"
        #expect(ActionButtonRole.defaultRole(in: .slot(.reauthenticate, occupied)) == .continue)
    }

    @Test("Enquanto se verifica o início de sessão, a janela não tem botões")
    func noDefaultWhileVerifyingTheSignIn() {
        let model = ReauthenticateModel(account: walter)
        model.browserOpened(secondsLeft: 300, occupiedPort: 1455, isReturn: { _ in true })
        model.pastedAddress = "http://127.0.0.1:1455/auth/callback?code=x"
        model.verifying()

        #expect(ActionButtonRole.defaultRole(in: .slot(.reauthenticate, model)) == nil)
    }

    @Test("Quando o estado mudou desde a confirmação, «Cancel», e nunca «Review»")
    func cancelWhenTheStateChanged() {
        let changed = ChangedSinceConfirmed(pool: .work, changes: [.left(dora)])

        #expect(ActionButtonRole.defaultRole(in: .changed(changed)) == .cancel)
    }

    @Test("Na ação interrompida, «Keep As Is», e nunca «Restore Previous State»")
    func keepAsIsInTheInterruptedAction() {
        let disabled = PoolListing(
            pool: .work, version: nil, accounts: [account("w…@example.com", state: .disabled), dora],
            unreadableAccountCount: 0)
        let interrupted = InterruptedAction(disableEntry, now: disabled, readAt: now)

        #expect(ActionButtonRole.defaultRole(in: .interrupted(interrupted)) == .keepAsIs)
    }

    @Test("Na ação interrompida com o pool por ler, «Done»")
    func doneInTheInterruptedActionNotRead() {
        let notRead = InterruptedActionNotRead(disableEntry, stop: .targetUnreachable(.work), readAt: now)

        #expect(ActionButtonRole.defaultRole(in: .interruptedNotRead(notRead)) == .done)
    }

    @Test("Quando a ação parou antes de escrever, «Done»")
    func doneWhenTheActionStopped() {
        #expect(ActionButtonRole.defaultRole(in: .stopped(.targetUnreachable(.work))) == .done)
    }

    @Test("No resultado, «Done», também quando oferece «Try Again», como na recusa de identidade")
    func doneInTheResult() {
        let done = ActionResult(mark: .done, title: "Disabled", body: "Verified in Work.")
        let wrongAccount = ActionResult(
            mark: .notDone, title: "Wrong account", body: "Another account signed in.", offersTryAgain: true)

        #expect(ActionButtonRole.defaultRole(in: .result(done)) == .done)
        #expect(ActionButtonRole.defaultRole(in: .result(wrongAccount)) == .done)
    }
}
