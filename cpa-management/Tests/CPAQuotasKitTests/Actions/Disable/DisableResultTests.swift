import Foundation
import Testing

@testable import CPAQuotasKit

// O resultado de desativar e de reativar em cada desfecho que a janela mostra,
// a partir do que o caminho comum devolve. As contas são fictícias.

private func account(_ address: String, in pool: Pool = .work, state: AccountState = .active) -> Account {
    let name = "claude-\(address)"
    return Account(
        pool: pool, provider: .claude, id: CredentialID(name), credentialName: CredentialName(name),
        identityHash: AccountHash(hex: name), maskedAddress: address, state: state, priority: 1, modelPauses: [],
        windows: [])
}

private let walter = account("w…@example.com")

private func outcome(
    _ kind: ChangeOutcome.Kind, unchanged: [Pool] = [.personal, .studio], changed: [Pool] = [],
    unverified: [Pool] = [], lastReading: [Account] = [walter], leftAsIs: [Account] = [], unanswered: Bool = false
) -> ChangeOutcome {
    ChangeOutcome(
        kind: kind, unchangedPools: unchanged, changedPools: changed, unverifiedPools: unverified,
        lastReading: PoolListing(pool: .work, version: nil, accounts: lastReading, unreadableAccountCount: 0),
        leftAsIs: leftAsIs, hadUnansweredWrite: unanswered)
}

@Suite("O resultado de desativar e de reativar")
struct DisableResultTests {
    @Test("Feita, com um pool por ler: diz o que ficou por verificar")
    func doneWithAPoolNotRead() {
        let result = DisableWording.result(
            of: .disable, on: walter, outcome(.done, unchanged: [.personal], unverified: [.studio]))

        #expect(result.mark == .done)
        #expect(
            result.body
                == "Verified: Work changed. Personal did not change. Studio was not read: not verified there.")
    }

    @Test("Reativar que falha e é reposto: «Could not enable…», e o pool por ler fica dito")
    func enableRestoredWithAPoolNotRead() {
        let result = DisableWording.result(
            of: .enable, on: walter, outcome(.restored, unchanged: [.personal], unverified: [.studio]))

        #expect(result.mark == .notDone)
        #expect(result.title == "Could not enable Claude · w…@example.com in Work")
        #expect(
            result.body
                == "Work did not confirm the change. The previous state was restored and verified. Nothing changed. Studio was not read: not verified there."
        )
    }

    @Test("A reposição de reativar falhou: a última leitura diz que a conta ficou ativa")
    func enableNotRestored() {
        let result = DisableWording.result(of: .enable, on: walter, outcome(.notRestored))

        #expect(result.mark == .notRestored)
        #expect(result.title == "Could not restore Claude · w…@example.com in Work")
        #expect(
            result.body
                == "Work did not confirm the change, and restoring the previous state failed. Last read: the account is enabled in Work. Personal and Studio did not change."
        )
    }

    @Test("A reposição falhou e a conta já não está no pool, ou tem o `name` repetido")
    func notRestoredWithoutATarget() {
        let gone = DisableWording.result(of: .disable, on: walter, outcome(.notRestored, lastReading: []))
        let twice = DisableWording.result(
            of: .disable, on: walter, outcome(.notRestored, lastReading: [walter, account("w…@example.com")]))

        #expect(gone.body.contains(" Claude · w…@example.com is no longer in Work. "))
        #expect(twice.body.contains(" Duplicate account in Work. "))
    }

    // MARK: - Quando a app não sabe o que ficou no pool (ADR 0021)

    @Test("A conta mudada por outra mão durante a ação fica como está, e o resultado di-lo com o triângulo")
    func leftAsIs() {
        let enabled = DisableWording.result(of: .disable, on: walter, outcome(.leftAsIs, leftAsIs: [walter]))
        let disabledWalter = account("w…@example.com", state: .disabled)
        let disabled = DisableWording.result(
            of: .enable, on: walter, outcome(.leftAsIs, lastReading: [disabledWalter], leftAsIs: [disabledWalter]))

        #expect(enabled.mark == .notDone)
        #expect(enabled.title == "Could not disable Claude · w…@example.com in Work")
        #expect(
            enabled.body
                == "Work did not confirm the change. Claude · w…@example.com changed during the action and was left as it is. Last read: the account is enabled in Work."
        )
        #expect(disabled.title == "Could not enable Claude · w…@example.com in Work")
        #expect(
            disabled.body
                == "Work did not confirm the change. Claude · w…@example.com changed during the action and was left as it is. Last read: the account is disabled in Work."
        )
    }

    @Test("Com o pool alvo por ler depois da escrita aceite: «Could not verify…», e nada foi reposto")
    func notVerifiedAfterAnAcceptedWrite() {
        let result = DisableWording.result(of: .disable, on: walter, outcome(.notVerified))

        #expect(result.mark == .notDone)
        #expect(result.title == "Could not verify Claude · w…@example.com in Work")
        #expect(
            result.body
                == "Work accepted the change and did not answer afterwards: not verified. Nothing was restored.")
    }

    @Test("Com a escrita também sem resposta, o corpo diz que o pool não respondeu a nenhuma das duas")
    func notVerifiedAfterAWriteWithoutAnAnswer() {
        let result = DisableWording.result(
            of: .enable, on: walter, outcome(.notVerified, unverified: [.studio], unanswered: true))

        #expect(result.mark == .notDone)
        #expect(result.title == "Could not verify Claude · w…@example.com in Work")
        #expect(
            result.body
                == "Work did not answer the change or the read after it: not verified. Nothing was restored. Studio was not read: not verified there."
        )
    }

    @Test("A escrita sem resposta com a conta como estava: diz a última leitura e que ainda pode mudar")
    func mayStillBeApplied() {
        let result = DisableWording.result(of: .disable, on: walter, outcome(.mayStillBeApplied, unanswered: true))

        #expect(result.mark == .notDone)
        #expect(result.title == "Could not disable Claude · w…@example.com in Work")
        #expect(
            result.body
                == "Work did not answer the change. Last read: the account is active. The change may still be applied.")
        #expect(!result.body.contains("Nothing changed"))
    }

    @Test(
        "A última leitura da escrita sem resposta diz «disabled» ao reativar e «enabled» numa conta que não estava ativa"
    )
    func mayStillBeAppliedInEveryState() {
        let disabledWalter = account("w…@example.com", state: .disabled)
        let expiredWalter = account("w…@example.com", state: .tokenExpired)
        let enabling = DisableWording.result(
            of: .enable, on: disabledWalter, outcome(.mayStillBeApplied, lastReading: [disabledWalter], unanswered: true))
        let disablingExpired = DisableWording.result(
            of: .disable, on: expiredWalter, outcome(.mayStillBeApplied, lastReading: [expiredWalter], unanswered: true))

        #expect(enabling.title == "Could not enable Claude · w…@example.com in Work")
        #expect(
            enabling.body
                == "Work did not answer the change. Last read: the account is disabled. The change may still be applied.")
        #expect(disablingExpired.title == "Could not disable Claude · w…@example.com in Work")
        #expect(
            disablingExpired.body
                == "Work did not answer the change. Last read: the account is enabled. The change may still be applied.")
    }

    @Test("Nos três desfechos do ADR 0021, um outro pool que mudou durante a ação fica dito")
    func anotherPoolChangedIsSaid() {
        func body(_ kind: ChangeOutcome.Kind, leftAsIs: [Account] = []) -> String {
            DisableWording.result(
                of: .disable, on: walter,
                outcome(kind, unchanged: [.studio], changed: [.personal], leftAsIs: leftAsIs, unanswered: true)
            ).body
        }

        #expect(
            body(.leftAsIs, leftAsIs: [walter])
                == "Work did not confirm the change. Claude · w…@example.com changed during the action and was left as it is. Last read: the account is enabled in Work. Personal changed during the action."
        )
        #expect(
            body(.mayStillBeApplied)
                == "Work did not answer the change. Last read: the account is active. The change may still be applied. Personal changed during the action."
        )
        #expect(
            body(.notVerified)
                == "Work did not answer the change or the read after it: not verified. Nothing was restored. Personal changed during the action."
        )
    }
}
