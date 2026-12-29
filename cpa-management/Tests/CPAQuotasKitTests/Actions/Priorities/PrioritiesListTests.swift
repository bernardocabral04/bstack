import Foundation
import Testing

@testable import CPAQuotasKit

// A lista das prioridades: as contas de um provider num pool, de cima para
// baixo, com as setas e as juntas, e quando «Change Priorities» aplica.

@MainActor
@Suite("A lista das prioridades")
struct PrioritiesListTests {
    private typealias Sample = PrioritiesSample

    private static let personal = Sample.listing([
        Sample.account("m…@example.org", priority: 1),
        Sample.account("a…@example.com", priority: 3),
        Sample.account("c…@example.com", provider: .codex, priority: 0),
        Sample.account("b…@example.org", priority: 3),
        Sample.account("d…@example.org", priority: 0),
    ])

    private static func list() -> PrioritiesList {
        PrioritiesList(personal, provider: .claude)
    }

    @Test("Abre com as contas do provider de cima para baixo, a preferida em cima, e só as desse provider")
    func opensWithTheProviderAccountsPreferredOnTop() {
        let list = Self.list()

        #expect(list.accounts.map(\.maskedAddress) == ["a…@example.com", "b…@example.org", "m…@example.org", "d…@example.org"])
        #expect(list.provider == .claude)
        #expect(list.pool == .personal)
    }

    @Test("Há uma junta entre cada duas contas seguidas: as que têm o mesmo número alternam")
    func aJointBetweenEachTwoAccounts() {
        let list = Self.list()

        #expect(list.joints == [.alternatesWith, .then, .then])
    }

    @Test("Uma junta alterna entre «then» e «alternates with»")
    func aJointToggles() {
        let list = Self.list()

        list.toggleJoint(1)
        #expect(list.joints == [.alternatesWith, .alternatesWith, .then])
        list.toggleJoint(1)
        #expect(list.joints == [.alternatesWith, .then, .then])
    }

    @Test("As setas sobem e descem uma conta; as juntas ficam no seu lugar")
    func theArrowsMoveAnAccount() {
        let list = Self.list()

        list.moveUp(2)
        #expect(list.accounts.map(\.maskedAddress) == ["a…@example.com", "m…@example.org", "b…@example.org", "d…@example.org"])
        list.moveDown(0)
        #expect(list.accounts.map(\.maskedAddress) == ["m…@example.org", "a…@example.com", "b…@example.org", "d…@example.org"])
        #expect(list.joints == [.alternatesWith, .then, .then])
    }

    @Test("A conta de cima não sobe e a de baixo não desce")
    func theEndsDoNotMove() {
        let list = Self.list()

        #expect(!list.canMoveUp(0))
        #expect(list.canMoveUp(1))
        #expect(list.canMoveDown(2))
        #expect(!list.canMoveDown(3))
        list.moveUp(0)
        list.moveDown(3)
        #expect(list.accounts.map(\.maskedAddress) == ["a…@example.com", "b…@example.org", "m…@example.org", "d…@example.org"])
    }

    @Test("A ordem escolhida são os degraus: as contas que alternam ficam no mesmo degrau")
    func theChosenOrderIsSteps() {
        let list = Self.list()
        list.toggleJoint(0)
        list.toggleJoint(2)

        #expect(
            list.steps.map { $0.map(\.value) } == [
                ["claude-a…@example.com"], ["claude-b…@example.org"], ["claude-m…@example.org", "claude-d…@example.org"],
            ])
    }

    @Test("«Change Priorities» fica apagado enquanto a ordem for a de agora")
    func changeIsOffWhileTheOrderIsTheCurrentOne() {
        let list = Self.list()
        #expect(!list.canChange)

        list.moveUp(2)
        #expect(list.canChange)
        list.moveDown(1)
        #expect(!list.canChange)

        // Trocar duas contas que alternam não muda a ordem.
        list.moveDown(0)
        #expect(!list.canChange)

        list.toggleJoint(2)
        #expect(list.canChange)
    }

    @Test("Os números a escrever são os da regra do ticket 16, só das contas cujo número muda")
    func theWritesFollowTheRule() {
        let list = Self.list()
        // b deixa de alternar com a: só o número de b muda.
        list.toggleJoint(0)
        #expect(
            list.writes == [PriorityWrite(credentialName: CredentialName("claude-b…@example.org"), from: 3, to: 2)])

        // m sobe para o degrau de cima, a alternar com a e b; d fica no
        // seguinte. As que sobem vão primeiro.
        let other = Self.list()
        other.moveUp(2)
        other.toggleJoint(1)
        #expect(
            other.writes == [
                PriorityWrite(credentialName: CredentialName("claude-m…@example.org"), from: 1, to: 3),
                PriorityWrite(credentialName: CredentialName("claude-d…@example.org"), from: 0, to: 2),
            ])
    }

    @Test("«Change Priorities» e «Cancel» dão a escolha a quem espera por ela")
    func theGestureAnswersTheWait() async {
        let list = Self.list()
        list.moveUp(2)
        list.change()
        #expect(await list.choice() != nil)

        let other = Self.list()
        other.cancel()
        #expect(await other.choice() == nil)
    }

    @Test("Com a ordem de agora, «Change Priorities» não faz nada")
    func changeDoesNothingWithTheCurrentOrder() async {
        let list = Self.list()
        list.change()
        list.cancel()
        #expect(await list.choice() == nil)
    }
}
