import Foundation
import Testing

@testable import CPAQuotasKit

// Os textos comuns da janela da ação, escritos como os ADR 0012 e 0018 os
// escrevem. As contas são fictícias.

@Suite("Os textos comuns da janela da ação")
struct ActionWordingTests {
    private let walter = actionAccount("w…@example.com")

    private func outcome(
        _ kind: ChangeOutcome.Kind, unchanged: [Pool] = [.personal, .studio], changed: [Pool] = [],
        unverified: [Pool] = []
    ) -> ChangeOutcome {
        ChangeOutcome(
            kind: kind, unchangedPools: unchanged, changedPools: changed, unverifiedPools: unverified,
            lastReading: actionListing(.work, [walter]))
    }

    @Test("A conta diz-se pelo provider e pelo endereço mascarado")
    func theAccount() {
        #expect(ActionWording.account(walter) == "Claude · w…@example.com")
    }

    @Test("A leitura do pool e os botões")
    func readingAndButtons() {
        #expect(ActionWording.reading(.work) == "Reading Work…")
        #expect(ActionWording.cancel == "Cancel")
        #expect(ActionWording.done == "Done")
        #expect(ActionWording.review == "Review")
        #expect(ActionWording.tryAgain == "Try Again")
    }

    @Test("Os passos")
    func theSteps() {
        #expect(ActionWording.step(.targetUnchanged(.work)) == "Work unchanged since you confirmed")
        #expect(
            ActionWording.step(.targetUnchanged(.personal, since: .prioritiesList))
                == "Personal unchanged since you chose the order")
        #expect(
            ActionWording.step(.targetUnchanged(.work, since: .interruptedAction))
                == "Work unchanged since the window showed it")
        #expect(ActionWording.step(.writing("Disabling…")) == "Disabling…")
        #expect(ActionWording.step(.verifying) == "Verifying the pools…")
        #expect(ActionWording.step(.restoring) == "Restoring the previous state…")
    }

    @Test("A recusa por o estado ter mudado: o título, o que mudou e o que fazer")
    func theRefusal() {
        let dora = actionAccount("d…@example.org", state: .disabled, priority: 3)
        let changed = ChangedSinceConfirmed(
            pool: .work,
            changes: [
                .left(walter), .joined(actionAccount("n…@example.org")), .state(dora, was: .active),
                .priority(dora, was: 1), .state(actionAccount("k…@example.org"), was: .disabled),
                .state(actionAccount("r…@example.org", provider: .codex, state: .tokenExpired), was: .active),
            ])

        #expect(changed.since == .confirmation)
        #expect(ActionWording.changedTitle(of: changed) == "Work changed since you confirmed")
        #expect(
            ActionWording.changes(changed) == [
                "Claude · w…@example.com is no longer in Work.",
                "Claude · n…@example.org was added to Work.",
                "Claude · d…@example.org · Disabled",
                "Claude · d…@example.org changed priority.",
                "Claude · k…@example.org · Active",
                "Codex · r…@example.org · Token expired",
            ])
        #expect(
            ActionWording.changedClosing(of: changed) == "Nothing was written. Review the new state and confirm again.")
    }

    @Test("A recusa de mudar prioridades, que não tem confirmação: fala na ordem escolhida")
    func theRefusalOfChangingPriorities() {
        let changed = ChangedSinceConfirmed(
            pool: .personal, changes: [.priority(walter, was: 1)], since: .prioritiesList)

        #expect(ActionWording.changedTitle(of: changed) == "Personal changed since you chose the order")
        #expect(
            ActionWording.changedClosing(of: changed) == "Nothing was written. Review the new state and choose again.")
    }

    @Test("A recusa a meio da reposição de uma ação interrompida, que não tem confirmação: fala na janela")
    func theRefusalOfRestoringAnInterruptedAction() {
        let changed = ChangedSinceConfirmed(
            pool: .work, changes: [.priority(walter, was: 1)], since: .interruptedAction)

        #expect(ActionWording.changedTitle(of: changed) == "Work changed since the window showed it")
        #expect(
            ActionWording.changedClosing(of: changed) == "Nothing was written. Review the new state and choose again.")
    }

    @Test("O que os outros pools ficaram: não mudaram, mudaram, ou ficaram por verificar")
    func theOtherPools() {
        #expect(ActionWording.otherPools(outcome(.done)) == "Personal and Studio did not change.")
        #expect(
            ActionWording.otherPools(outcome(.done, unchanged: [.personal], unverified: [.studio]))
                == "Personal did not change. Studio was not read: not verified there.")
        #expect(
            ActionWording.otherPools(outcome(.done, unchanged: [], unverified: [.personal, .studio]))
                == "Personal and Studio were not read: not verified there.")
        #expect(
            ActionWording.otherPools(outcome(.restored, unchanged: [.studio], changed: [.personal]))
                == "Studio did not change. Personal changed during the action.")
    }

    @Test("Um pool por ler, na confirmação")
    func theUnreadPoolsInTheConfirmation() {
        #expect(ActionWording.unreadPools([]) == nil)
        #expect(
            ActionWording.unreadPools([.studio])
                == "Studio was not read. The list of other pools with this account may be incomplete.")
        #expect(
            ActionWording.unreadPools([.personal, .studio])
                == "Personal and Studio were not read. The list of other pools with this account may be incomplete.")
    }

    @Test("Com outras contas do provider mudadas no pool alvo, cada uma diz-se no lugar de «Nothing changed.»")
    func otherAccountsChangedInsteadOfNothingChanged() {
        var restored = outcome(.restored)
        restored.otherAccountsChanged = [actionAccount("d…@example.org"), actionAccount("m…@example.org")]
        var notApplied = outcome(.notApplied)
        notApplied.otherAccountsChanged = [actionAccount("d…@example.org")]

        #expect(
            ActionWording.notConfirmed(restored, in: .work)
                == "Work did not confirm the change. The previous state was restored and verified. Claude · d…@example.org changed during the action. Claude · m…@example.org changed during the action."
        )
        #expect(
            ActionWording.notConfirmed(notApplied, in: .work)
                == "Work did not confirm the change. Claude · d…@example.org changed during the action.")
    }

    @Test("A reposição escrita com o pool alvo por ler depois dela não se verificou")
    func theRestoreWrittenBackIsNotVerified() {
        var written = outcome(.notVerified)
        written.wasWrittenBack = true
        written.hadUnansweredWrite = true

        #expect(
            ActionWording.notConfirmed(written, in: .work)
                == "Work did not confirm the change. The previous state was written back, and Work did not answer afterwards: not verified."
        )
    }

    @Test("Desativar ou reativar com a escrita recusada e o pool alvo por ler depois: o pool recusou (ask 37)")
    func aRefusedWriteWithTheTargetNotReadAfter() {
        func refused(_ action: ChangeLogAction, changed: [Pool] = [], readAfter: Bool = false) -> ChangeOutcome {
            var outcome = outcome(.notApplied, unchanged: [.personal, .studio].filter { !changed.contains($0) }, changed: changed)
            outcome.hadRefusedWrite = true
            outcome.targetNotReadAfter = !readAfter
            outcome.action = action
            return outcome
        }

        for action in [ChangeLogAction.disable, .enable] {
            #expect(
                ActionWording.notConfirmed(refused(action), in: .work)
                    == "Work refused the change and did not answer afterwards. Nothing changed.")
        }
        // Fora da linha do ADR 0003, ficam os textos de antes.
        #expect(
            ActionWording.notConfirmed(refused(.changePriorities), in: .work)
                == "Work did not confirm the change. Nothing changed.")
        #expect(
            ActionWording.notConfirmed(refused(.disable, changed: [.personal]), in: .work)
                == "Work did not confirm the change. Personal changed during the action.")
        #expect(
            ActionWording.notConfirmed(refused(.disable, readAfter: true), in: .work)
                == "Work did not confirm the change. Nothing changed.")
    }

    @Test("Uma mudança aceite só em parte com o pool alvo por ler depois (ask 37)")
    func acceptedOnlyInPartWithTheTargetNotReadAfter() {
        var partial = outcome(.notVerified)
        partial.hadRefusedWrite = true

        #expect(
            ActionWording.notConfirmed(partial, in: .work)
                == "Work accepted only part of the change and did not answer afterwards: not verified. Nothing was restored."
        )
        #expect(
            ActionWording.notConfirmed(outcome(.notVerified), in: .work)
                == "Work accepted the change and did not answer afterwards: not verified. Nothing was restored.")
    }

    @Test("A alteração que não se confirmou: reposta, não feita, ou por repor")
    func theChangeThatWasNotConfirmed() {
        #expect(
            ActionWording.notConfirmed(outcome(.restored), in: .work)
                == "Work did not confirm the change. The previous state was restored and verified. Nothing changed.")
        #expect(
            ActionWording.notConfirmed(outcome(.restored, unchanged: [.studio], changed: [.personal]), in: .work)
                == "Personal changed during the action. The previous state of Work was restored and verified.")
        #expect(
            ActionWording.notConfirmed(outcome(.notApplied), in: .work)
                == "Work did not confirm the change. Nothing changed.")
        #expect(
            ActionWording.notConfirmed(outcome(.notApplied, unchanged: [.studio], changed: [.personal]), in: .work)
                == "Work did not confirm the change. Personal changed during the action.")
        #expect(
            ActionWording.notConfirmed(outcome(.notRestored), in: .work)
                == "Work did not confirm the change, and restoring the previous state failed.")
    }

    @Test("O símbolo do resultado: o visto, o triângulo ou o octógono")
    func theMark() {
        #expect(ActionWording.mark(of: .done) == .done)
        #expect(ActionWording.mark(of: .notApplied) == .notDone)
        #expect(ActionWording.mark(of: .restored) == .notDone)
        #expect(ActionWording.mark(of: .notRestored) == .notRestored)
        // A app não sabe o que ficou, ou deixou uma conta como outra mão a pôs:
        // a ação não se fez, e nenhuma reposição falhou (ADR 0021).
        #expect(ActionWording.mark(of: .leftAsIs) == .notDone)
        #expect(ActionWording.mark(of: .mayStillBeApplied) == .notDone)
        #expect(ActionWording.mark(of: .notVerified) == .notDone)
    }

    @Test("A ação que parou antes de escrever")
    func theStops() {
        func result(_ stop: ActionStop) -> ActionResult {
            ActionWording.stopped(stop) { _, _ in
                (title: "No access · key rejected", remedy: "Work rejected the stored key. Store the current one with the keys script.")
            }
        }

        #expect(
            result(.targetUnreachable(.work))
                == ActionResult(mark: .notDone, title: "Work unreachable", body: "Work did not answer. Nothing was written."))
        #expect(
            result(.accountNotFound(walter))
                == ActionResult(
                    mark: .notDone, title: "Account not found",
                    body: "Claude · w…@example.com is no longer in Work. Nothing changed."))
        #expect(
            result(.targetNoAccess(.work, .keyRejected))
                == ActionResult(
                    mark: .notDone, title: "No access · key rejected",
                    body: "Work rejected the stored key. Store the current one with the keys script. Nothing was written."))
        #expect(
            result(.unavailable(.pool(.incomplete), in: .work))
                == ActionResult(mark: .notDone, title: "Work incomplete", body: "Nothing was written."))
        #expect(
            result(.unavailable(.pool(.unknownVersion), in: .work)).title == "Unknown CLIProxyAPI version in Work")
        #expect(result(.unavailable(.account(.duplicateAccount), in: .work)).title == "Duplicate account in Work")
        #expect(
            result(.unavailable(.account(.requiresVersion(CPAVersion(major: 8, minor: 0, patch: 53))), in: .work)).title
                == "Requires CLIProxyAPI 8.0.53 in Work")
        #expect(
            result(.changeLogNotSaved(.work))
                == ActionResult(mark: .notDone, title: "Could not save the change log", body: "Nothing was written."))
        // Nenhuma paragem oferece «Try Again».
        #expect(!result(.targetUnreachable(.work)).offersTryAgain)
    }

    @Test("O estado de uma conta escreve-se como a linha da conta o escreve")
    func theStateOfAnAccount() {
        for state in AccountState.allCases where state != .active {
            #expect(ActionWording.state(state) == AccountWording.stateLabel(of: state)?.text)
        }
        #expect(ActionWording.state(.active) == "Active")
    }
}
