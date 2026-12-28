import Foundation
import Testing

@testable import CPAQuotasKit

private let walter = actionAccount("w…@example.com", priority: -1)
private let dora = actionAccount("d…@example.org", priority: -2)
private let inPersonal = actionAccount("m…@example.org", pool: .personal, priority: 3)
private let inStudio = actionAccount("k…@example.org", pool: .studio, state: .disabled)

/// As leituras dos três pools, com o Work a ter as contas dadas.
private func reads(
    work: [Account] = [walter, dora],
    personal: PoolRead = .read(actionListing(.personal, [inPersonal])),
    studio: PoolRead = .read(actionListing(.studio, [inStudio]))
) -> [Pool: PoolRead] {
    [.work: .read(actionListing(.work, work)), .personal: personal, .studio: studio]
}

/// A mesma conta com outro estado, outra prioridade ou outras medições.
private func changed(
    _ account: Account,
    state: AccountState? = nil,
    priority: Int? = nil,
    pauses: [ModelPause]? = nil,
    windows: [QuotaWindow]? = nil
) -> Account {
    Account(
        pool: account.pool,
        provider: account.provider,
        id: account.id,
        credentialName: account.credentialName,
        identityHash: account.identityHash,
        maskedAddress: account.maskedAddress,
        state: state ?? account.state,
        priority: priority ?? account.priority,
        modelPauses: pauses ?? account.modelPauses,
        windows: windows ?? account.windows
    )
}

private func compare(
    _ requested: [RequestedChange],
    before: [Pool: PoolRead] = reads(),
    after: [Pool: PoolRead]
) -> PoolsComparison {
    PoolsComparison(target: .work, requested: requested, before: before, after: after)
}

private let disableWalter = [RequestedChange(walter.credentialName, disabled: true)]

@Suite("A comparação dos pools: o alvo")
struct ComparedTargetTests {
    @Test("O alvo mudou como pedido e os outros pools não mudaram: a ação confirma-se")
    func confirmed() {
        let comparison = compare(disableWalter, after: reads(work: [changed(walter, state: .disabled), dora]))

        #expect(comparison.target == .asRequested)
        #expect(comparison.unchangedPools == [.personal, .studio])
        #expect(comparison.changedPools.isEmpty)
        #expect(comparison.isConfirmed)
    }

    @Test("O alvo ficou como estava: a alteração não se aplicou")
    func notApplied() {
        let comparison = compare(disableWalter, after: reads())

        #expect(comparison.target == .asBefore)
        #expect(comparison.isConfirmed == false)
    }

    @Test("Reativar confirma-se quando a conta deixa de estar desativada, seja qual for o estado novo")
    func enabled() {
        let before = reads(work: [changed(walter, state: .disabled), dora])
        let after = reads(work: [changed(walter, state: .tokenExpired), dora])

        let comparison = compare([RequestedChange(walter.credentialName, disabled: false)], before: before, after: after)

        #expect(comparison.target == .asRequested)
    }

    @Test("Uma mudança de prioridades confirma-se quando cada conta fica com o número pedido")
    func priorities() {
        let requested = [
            RequestedChange(dora.credentialName, priority: -1),
            RequestedChange(walter.credentialName, priority: -2),
        ]

        let swapped = compare(requested, after: reads(work: [changed(walter, priority: -2), changed(dora, priority: -1)]))
        let halfway = compare(requested, after: reads(work: [walter, changed(dora, priority: -1)]))

        #expect(swapped.target == .asRequested)
        #expect(halfway.target == .other)
        #expect(halfway.isConfirmed == false)
    }

    @Test("Outra conta do alvo mudou além do pedido: não é o que se pediu")
    func otherAccountChanged() {
        let after = reads(work: [changed(walter, state: .disabled), changed(dora, priority: 7)])

        #expect(compare(disableWalter, after: after).target == .other)
    }

    @Test("Uma conta que entrou ou saiu do alvo: não é o que se pediu")
    func accountsDiffer() {
        let disabled = changed(walter, state: .disabled)

        #expect(compare(disableWalter, after: reads(work: [disabled])).target == .other)
        #expect(
            compare(disableWalter, after: reads(work: [disabled, dora, actionAccount("n…@example.com")])).target
                == .other)
    }

    @Test("Uma conta do alvo que ficou ilegível: não é o que se pediu")
    func unreadableAfter() {
        var after = reads()
        after[.work] = .partial(actionListing(.work, unreadable: 1, [changed(walter, state: .disabled)]))

        #expect(compare(disableWalter, after: after).target == .other)
    }

    @Test("O alvo não foi lido depois: nada se sabe dele")
    func targetNotRead() {
        var after = reads()
        after[.work] = .unreachable(.timedOut)

        let comparison = compare(disableWalter, after: after)

        #expect(comparison.target == .notRead)
        #expect(comparison.isConfirmed == false)
    }

    @Test("Sem campos pedidos, como numa reautenticação, o alvo confirma-se por não ter mudado")
    func nothingRequested() {
        let after = reads(work: [changed(walter, state: .active), dora])
        let before = reads(work: [changed(walter, state: .tokenExpired), dora])

        #expect(compare([], before: before, after: after).target == .asRequested)
        #expect(compare([], before: before, after: reads(work: [changed(walter, priority: 4), dora])).target == .other)
    }

    @Test("Um pedido para uma conta que não é uma só credencial do alvo nunca se confirma")
    func requestWithoutSingleCredential() {
        let stranger = [RequestedChange(CredentialName("claude-nobody"), disabled: true)]

        let disabledAnyway = reads(work: [changed(walter, state: .disabled), dora])

        #expect(compare(stranger, after: reads()).target == .asBefore)
        #expect(compare(stranger, after: disabledAnyway).target == .other)
    }
}

@Suite("A comparação dos pools: o que não se compara")
struct ComparedFieldsTests {
    @Test("Medições, pausas e tokens mudam sozinhos e não contam como mudança")
    func ignoresReadings() {
        let reading = QuotaWindow(
            name: "7d", kind: .general, duration: 604_800, reset: actionsNow.addingTimeInterval(3600),
            reading: Reading(remainingPercent: 41, observedAt: actionsNow))
        let pause = ModelPause(model: "opus", until: actionsNow.addingTimeInterval(600), httpStatus: 429)
        let after = reads(
            work: [changed(walter, state: .disabled), changed(dora, state: .tokenExpired, pauses: [pause], windows: [reading])],
            personal: .read(actionListing(.personal, [changed(inPersonal, state: .needsReauthentication, windows: [reading])]))
        )

        let comparison = compare(disableWalter, after: after)

        #expect(comparison.target == .asRequested)
        #expect(comparison.unchangedPools == [.personal, .studio])
        #expect(comparison.isConfirmed)
    }

    @Test("A ordem em que o pool responde as contas não conta como mudança")
    func ignoresOrder() {
        #expect(compare(disableWalter, after: reads(work: [dora, changed(walter, state: .disabled)])).target == .asRequested)
    }
}

@Suite("A comparação dos pools: os outros pools")
struct ComparedOtherPoolsTests {
    private let workDone = [changed(walter, state: .disabled), dora]

    @Test(
        "Outro pool mudou em `disabled`, em `priority` ou nas contas que existem: a ação não se confirma",
        arguments: [
            [changed(inPersonal, state: .disabled)],
            [changed(inPersonal, priority: 9)],
            [],
            [inPersonal, actionAccount("n…@example.com", pool: .personal)],
        ])
    func otherPoolChanged(personal: [Account]) {
        let comparison = compare(
            disableWalter, after: reads(work: workDone, personal: .read(actionListing(.personal, personal))))

        #expect(comparison.target == .asRequested)
        #expect(comparison.changedPools == [.personal])
        #expect(comparison.unchangedPools == [.studio])
        #expect(comparison.isConfirmed == false)
    }

    @Test("Um pool que não foi lido antes fica fora da comparação, e a regra di-lo")
    func notReadBefore() {
        let before = reads(studio: .unreachable(.noConnection))
        let after = reads(work: workDone, studio: .read(actionListing(.studio, [])))

        let comparison = compare(disableWalter, before: before, after: after)

        #expect(comparison.notReadBefore == [.studio])
        #expect(comparison.unchangedPools == [.personal])
        #expect(comparison.changedPools.isEmpty)
        #expect(comparison.isConfirmed)
    }

    @Test("Um pool sem acesso antes também fica fora")
    func noAccessBefore() {
        let before = reads(personal: .noAccess(.noKey))

        let comparison = compare(disableWalter, before: before, after: reads(work: workDone, personal: .noAccess(.noKey)))

        #expect(comparison.notReadBefore == [.personal])
        #expect(comparison.notReadAfter.isEmpty)
        #expect(comparison.isConfirmed)
    }

    @Test("Um pool lido antes e por ler depois fica fora da comparação: a regra di-lo, e a ação confirma-se")
    func notReadAfter() {
        let comparison = compare(
            disableWalter, after: reads(work: workDone, personal: .unreachable(.timedOut)))

        #expect(comparison.target == .asRequested)
        #expect(comparison.notReadAfter == [.personal])
        #expect(comparison.notReadBefore.isEmpty)
        #expect(comparison.unchangedPools == [.studio])
        #expect(comparison.changedPools.isEmpty)
        #expect(comparison.isConfirmed)
    }

    @Test("Com os dois outros pools por ler, um antes e outro depois, a ação confirma-se e a regra diz os dois casos")
    func bothNotRead() {
        let before = reads(studio: .noAccess(.noKey))
        let after = reads(work: workDone, personal: .unreachable(.noConnection), studio: .noAccess(.noKey))

        let comparison = compare(disableWalter, before: before, after: after)

        #expect(comparison.notReadBefore == [.studio])
        #expect(comparison.notReadAfter == [.personal])
        #expect(comparison.unchangedPools.isEmpty)
        #expect(comparison.isConfirmed)
    }

    @Test("Uma reautenticação também se confirma com outro pool por ler depois")
    func reauthenticationNotReadAfter() {
        let before = reads(work: [changed(walter, state: .tokenExpired), dora])
        let after = reads(work: [walter, dora], studio: .unreachable(.timedOut))

        let comparison = compare([], before: before, after: after)

        #expect(comparison.notReadAfter == [.studio])
        #expect(comparison.isConfirmed)
    }

    @Test("Com um pool por ler depois, a ação continua por confirmar se o alvo não mudou como pedido ou se outro pool lido mudou")
    func notReadAfterDoesNotConfirmAlone() {
        let personalGone = PoolRead.unreachable(.timedOut)
        let notApplied = compare(disableWalter, after: reads(personal: personalGone))
        let otherChanged = compare(
            disableWalter,
            after: reads(
                work: workDone, personal: personalGone,
                studio: .read(actionListing(.studio, [changed(inStudio, priority: 5)]))))

        #expect(notApplied.target == .asBefore)
        #expect(notApplied.isConfirmed == false)
        #expect(otherChanged.changedPools == [.studio])
        #expect(otherChanged.isConfirmed == false)
    }

    @Test("Um pool em falta numa das leituras conta como não lido")
    func missing() {
        var before = reads()
        before[.personal] = nil

        #expect(compare(disableWalter, before: before, after: reads(work: workDone)).notReadBefore == [.personal])
    }

    @Test("Um pool que respondeu em parte compara-se pelo que veio")
    func partialOtherPool() {
        let partial = PoolRead.partial(actionListing(.personal, unreadable: 1, [inPersonal]))
        let same = compare(disableWalter, before: reads(personal: partial), after: reads(work: workDone, personal: partial))
        let fewer = compare(
            disableWalter, before: reads(personal: partial),
            after: reads(work: workDone, personal: .read(actionListing(.personal, [inPersonal]))))

        #expect(same.unchangedPools == [.personal, .studio])
        #expect(same.isConfirmed)
        #expect(fewer.changedPools == [.personal])
        #expect(fewer.isConfirmed == false)
    }

    @Test("Sem o alvo lido antes, não há com que comparar")
    func targetNotReadBefore() {
        var before = reads()
        before[.work] = .unreachable(.timedOut)

        let comparison = compare(disableWalter, before: before, after: reads(work: workDone))

        #expect(comparison.target == .notRead)
        #expect(comparison.isConfirmed == false)
    }
}
