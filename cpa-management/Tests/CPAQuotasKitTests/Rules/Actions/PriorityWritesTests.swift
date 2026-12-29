import Foundation
import Testing

@testable import CPAQuotasKit

/// Uma conta Claude do Work com a letra dada por endereço e esse número.
private func numbered(_ letter: String, _ priority: Int, provider: Provider = .claude) -> Account {
    actionAccount("\(letter)…@example.com", provider: provider, priority: priority)
}

/// As escritas para pôr as contas Claude do Work pela ordem dada, degrau a
/// degrau, dizendo cada conta pela sua letra.
private func writes(_ accounts: [Account], order steps: [[String]], of provider: Provider = .claude) -> [PriorityWrite]? {
    actionListing(.work, accounts).priorityWrites(
        of: provider,
        steps: steps.map { step in step.map { CredentialName("\(provider.name.lowercased())-\($0)…@example.com") } }
    )
}

/// Uma escrita, dizendo a conta pela sua letra.
private func moved(_ letter: String, _ from: Int, _ to: Int) -> PriorityWrite {
    PriorityWrite(credentialName: CredentialName("claude-\(letter)…@example.com"), from: from, to: to)
}

@Suite("Os números de uma mudança de prioridades")
struct PriorityWritesTests {
    private let pair = [numbered("a", -1), numbered("b", -2)]

    @Test("Com duas contas a −1 e −2, trocar a ordem são dois pedidos: sobe uma, depois desce a outra")
    func swap() {
        #expect(writes(pair, order: [["b"], ["a"]]) == [moved("b", -2, -1), moved("a", -1, -2)])
    }

    @Test("Pô-las a alternar é um pedido: ficam as duas com o número mais alto")
    func alternate() {
        #expect(writes(pair, order: [["a", "b"]]) == [moved("b", -2, -1)])
        #expect(writes(pair, order: [["b", "a"]]) == [moved("b", -2, -1)])
    }

    @Test("A ordem que já lá está, com números seguidos, não escreve nada")
    func sameOrder() {
        #expect(writes(pair, order: [["a"], ["b"]]) == [])
    }

    @Test("O degrau de cima fica com o número mais alto que o provider já tem, e cada degrau desce 1")
    func topKeepsHighest() {
        let accounts = [numbered("a", 5), numbered("b", 3), numbered("c", 1)]

        #expect(writes(accounts, order: [["c"], ["a"], ["b"]]) == [moved("c", 1, 5), moved("a", 5, 4)])
    }

    @Test("Só entram na lista as contas cujo número muda")
    func onlyChanged() {
        let accounts = [numbered("a", 2), numbered("b", 1), numbered("c", 0)]

        #expect(writes(accounts, order: [["a"], ["c"], ["b"]]) == [moved("c", 0, 1), moved("b", 1, 0)])
    }

    @Test("Contas que alternam ficam com o mesmo número, e o degrau seguinte desce 1")
    func alternatingStep() {
        let accounts = [numbered("a", 0), numbered("b", 0), numbered("c", 0), numbered("d", 0)]

        #expect(
            writes(accounts, order: [["a"], ["b", "c"], ["d"]])
                == [moved("b", 0, -1), moved("c", 0, -1), moved("d", 0, -2)])
    }

    @Test("Desfazer uma alternância: a de cima fica, a de baixo desce")
    func splitAlternating() {
        let accounts = [numbered("a", 4), numbered("b", 4)]

        #expect(writes(accounts, order: [["b"], ["a"]]) == [moved("a", 4, 3)])
    }

    @Test("As escritas saem por ordem: primeiro as contas que sobem, depois as que descem")
    func risingFirst() {
        let accounts = [numbered("a", 3), numbered("b", 2), numbered("c", 1), numbered("d", 0)]

        #expect(
            writes(accounts, order: [["b"], ["a"], ["d"], ["c"]])
                == [moved("b", 2, 3), moved("d", 0, 1), moved("a", 3, 2), moved("c", 1, 0)])
    }

    @Test("Um número que estava mais abaixo sobe para o seu degrau")
    func closesGap() {
        let accounts = [numbered("a", 5), numbered("b", 1)]

        #expect(writes(accounts, order: [["a"], ["b"]]) == [moved("b", 1, 4)])
    }

    @Test("Os números do outro provider não contam nem mudam")
    func otherProvider() {
        let accounts = pair + [numbered("z", 9, provider: .codex)]

        #expect(writes(accounts, order: [["b"], ["a"]]) == [moved("b", -2, -1), moved("a", -1, -2)])
    }

    @Test("A ordem em que o pool responde as contas não muda as escritas")
    func answerOrder() {
        #expect(writes(pair.reversed(), order: [["b"], ["a"]]) == [moved("b", -2, -1), moved("a", -1, -2)])
    }

    @Test(
        "Uma ordem que não tem cada conta do provider uma só vez não dá números",
        arguments: [
            [["a"]],
            [["a"], ["b"], ["a"]],
            [["a"], ["b"], ["c"]],
            [["a"], [], ["b"]],
            [],
        ])
    func invalidOrder(steps: [[String]]) {
        #expect(writes(pair, order: steps) == nil)
    }

    @Test("Com um `name` repetido no pool não há números: não se sabe em que conta se escreve")
    func repeatedCredential() {
        #expect(writes(pair + [numbered("a", 7)], order: [["a"], ["b"]]) == nil)
    }
}
