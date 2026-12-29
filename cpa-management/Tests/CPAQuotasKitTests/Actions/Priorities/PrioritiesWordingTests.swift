import Foundation
import Testing

@testable import CPAQuotasKit

// O que a janela diz de uma mudança de prioridades: a ordem que ficou, em
// qualquer forma que o CPA aceita, e o resultado de cada desfecho.

@Suite("Os textos de mudar prioridades")
struct PrioritiesWordingTests {
    private typealias Sample = PrioritiesSample

    private static func outcome(
        _ kind: ChangeOutcome.Kind, _ accounts: [Account], unchanged: [Pool] = [.work, .studio],
        changed: [Pool] = [], unverified: [Pool] = [], leftAsIs: [Account] = [], unanswered: Bool = false
    ) -> ChangeOutcome {
        ChangeOutcome(
            kind: kind, unchangedPools: unchanged, changedPools: changed, unverifiedPools: unverified,
            lastReading: Sample.listing(accounts), leftAsIs: leftAsIs, hadUnansweredWrite: unanswered)
    }

    private static let swapped = [
        Sample.account("a…@example.com", priority: 1),
        Sample.account("m…@example.org", priority: 2),
        Sample.account("c…@example.com", provider: .codex, priority: 0),
    ]

    @Test(
        "A ordem diz-se de cima para baixo, com «then» entre degraus e «alternating» nas contas que alternam",
        arguments: [
            ([("m…@example.org", 2), ("a…@example.com", 1)], "m…@example.org, then a…@example.com"),
            ([("m…@example.org", 4), ("a…@example.com", 4)], "a…@example.com and m…@example.org alternating"),
            (
                [("m…@example.org", 4), ("b…@example.org", 4), ("a…@example.com", 4)],
                "a…@example.com, b…@example.org and m…@example.org alternating"
            ),
            (
                [("b…@example.org", 1), ("m…@example.org", 2), ("a…@example.com", 1)],
                "m…@example.org, then a…@example.com and b…@example.org alternating"
            ),
            (
                [("d…@example.org", 0), ("b…@example.org", 3), ("m…@example.org", 1), ("a…@example.com", 3)],
                "a…@example.com and b…@example.org alternating, then m…@example.org, then d…@example.org"
            ),
        ])
    func theOrderIsSaidInAnyShape(accounts: [(String, Int)], said: String) {
        let listing = Sample.listing(accounts.map { Sample.account($0.0, priority: $0.1) })

        #expect(PrioritiesWording.order(of: .claude, in: listing) == said)
    }

    @Test("Feita: diz a ordem que ficou, que os outros pools não mudaram e que as sessões ficam onde estão")
    func done() {
        let result = PrioritiesWording.result(of: Self.outcome(.done, Self.swapped), for: .claude, in: .personal)

        #expect(result.mark == .done)
        #expect(result.title == "Changed Claude priorities in Personal")
        #expect(
            result.body
                == "Verified: the order in Personal is now m…@example.org, then a…@example.com. Work and Studio did not change. Sessions in progress stay on the account they are on."
        )
        // Não há «repor a ordem anterior» nem «Try Again».
        #expect(!result.offersTryAgain)
    }

    @Test("Feita com um pool por ler: diz que ali não se verificou")
    func doneWithAnUnreadPool() {
        let outcome = Self.outcome(.done, Self.swapped, unchanged: [.work], unverified: [.studio])

        let result = PrioritiesWording.result(of: outcome, for: .claude, in: .personal)

        #expect(
            result.body
                == "Verified: the order in Personal is now m…@example.org, then a…@example.com. Work did not change. Studio was not read: not verified there. Sessions in progress stay on the account they are on."
        )
    }

    @Test("Falhada a meio e reposta: di-lo, e que nada mudou")
    func restored() {
        let result = PrioritiesWording.result(of: Self.outcome(.restored, Self.swapped), for: .claude, in: .personal)

        #expect(result.mark == .notDone)
        #expect(result.title == "Could not change Claude priorities in Personal")
        #expect(result.body == "Personal did not confirm the change. The previous state was restored and verified. Nothing changed.")
        #expect(!result.offersTryAgain)
    }

    @Test("Não aplicada: o pool ficou como estava")
    func notApplied() {
        let result = PrioritiesWording.result(of: Self.outcome(.notApplied, Self.swapped), for: .claude, in: .personal)

        #expect(result.mark == .notDone)
        #expect(result.title == "Could not change Claude priorities in Personal")
        #expect(result.body == "Personal did not confirm the change. Nothing changed.")
    }

    @Test("A reposição também falhou: diz a ordem da última leitura e os outros pools")
    func notRestored() {
        let result = PrioritiesWording.result(
            of: Self.outcome(.notRestored, Self.swapped), for: .claude, in: .personal)

        #expect(result.mark == .notRestored)
        #expect(result.title == "Could not restore Claude priorities in Personal")
        #expect(
            result.body
                == "Personal did not confirm the change, and restoring the previous state failed. Last read: the order in Personal is m…@example.org, then a…@example.com. Work and Studio did not change."
        )
    }

    // MARK: - Quando a app não sabe o que ficou no pool (ADR 0021)

    @Test("Uma conta mudada por outra mão fica como está: o resultado diz a prioridade que leu")
    func leftAsIs() {
        let changed = Sample.account("m…@example.org", priority: 8)
        let result = PrioritiesWording.result(
            of: Self.outcome(.leftAsIs, [Self.swapped[0], changed], leftAsIs: [changed]), for: .claude, in: .personal)

        #expect(result.mark == .notDone)
        #expect(result.title == "Could not change Claude priorities in Personal")
        #expect(
            result.body
                == "Personal did not confirm the change. Claude · m…@example.org changed during the action and was left as it is. Last read: priority 8."
        )
    }

    @Test("Com o pool alvo por ler depois da escrita: «Could not verify Claude priorities in Personal»")
    func notVerified() {
        let accepted = PrioritiesWording.result(of: Self.outcome(.notVerified, Self.swapped), for: .claude, in: .personal)
        let unanswered = PrioritiesWording.result(
            of: Self.outcome(.notVerified, Self.swapped, unanswered: true), for: .claude, in: .personal)

        #expect(accepted.mark == .notDone)
        #expect(accepted.title == "Could not verify Claude priorities in Personal")
        #expect(
            accepted.body
                == "Personal accepted the change and did not answer afterwards: not verified. Nothing was restored.")
        #expect(unanswered.title == "Could not verify Claude priorities in Personal")
        #expect(
            unanswered.body
                == "Personal did not answer the change or the read after it: not verified. Nothing was restored.")
    }

    @Test("A escrita sem resposta com a ordem como estava: diz a ordem que leu e que ainda pode mudar")
    func mayStillBeApplied() {
        let result = PrioritiesWording.result(
            of: Self.outcome(.mayStillBeApplied, Self.swapped, unanswered: true), for: .claude, in: .personal)

        #expect(result.mark == .notDone)
        #expect(result.title == "Could not change Claude priorities in Personal")
        #expect(
            result.body
                == "Personal did not answer the change. Last read: the order in Personal is m…@example.org, then a…@example.com. The change may still be applied."
        )
    }

    @Test("Nos três desfechos do ADR 0021, um outro pool que mudou durante a ação fica dito")
    func anotherPoolChangedIsSaid() {
        let changed = Sample.account("m…@example.org", priority: 8)
        func body(_ kind: ChangeOutcome.Kind, leftAsIs: [Account] = []) -> String {
            PrioritiesWording.result(
                of: Self.outcome(
                    kind, leftAsIs.isEmpty ? Self.swapped : [Self.swapped[0], changed], unchanged: [.studio],
                    changed: [.work], leftAsIs: leftAsIs, unanswered: true),
                for: .claude, in: .personal
            ).body
        }

        #expect(
            body(.leftAsIs, leftAsIs: [changed])
                == "Personal did not confirm the change. Claude · m…@example.org changed during the action and was left as it is. Last read: priority 8. Work changed during the action."
        )
        #expect(
            body(.mayStillBeApplied)
                == "Personal did not answer the change. Last read: the order in Personal is m…@example.org, then a…@example.com. The change may still be applied. Work changed during the action."
        )
        #expect(
            body(.notVerified)
                == "Personal did not answer the change or the read after it: not verified. Nothing was restored. Work changed during the action."
        )
    }

    @Test("Nos três desfechos do ADR 0021, um outro pool por ler fica dito")
    func anotherPoolNotReadIsSaid() {
        let changed = Sample.account("m…@example.org", priority: 8)
        func body(_ kind: ChangeOutcome.Kind, leftAsIs: [Account] = []) -> String {
            PrioritiesWording.result(
                of: Self.outcome(
                    kind, leftAsIs.isEmpty ? Self.swapped : [Self.swapped[0], changed], unchanged: [.work],
                    unverified: [.studio], leftAsIs: leftAsIs, unanswered: true),
                for: .claude, in: .personal
            ).body
        }

        #expect(
            body(.leftAsIs, leftAsIs: [changed])
                == "Personal did not confirm the change. Claude · m…@example.org changed during the action and was left as it is. Last read: priority 8. Studio was not read: not verified there."
        )
        #expect(
            body(.mayStillBeApplied)
                == "Personal did not answer the change. Last read: the order in Personal is m…@example.org, then a…@example.com. The change may still be applied. Studio was not read: not verified there."
        )
        #expect(
            body(.notVerified)
                == "Personal did not answer the change or the read after it: not verified. Nothing was restored. Studio was not read: not verified there."
        )
    }

    @Test("O título do ecrã e dos passos, e o passo da escrita")
    func theTitleAndTheWritingStep() {
        #expect(PrioritiesWording.title(of: .codex, in: .work) == "Change Codex priorities in Work")
        #expect(PrioritiesWording.writingStep == "Changing priorities…")
    }
}
