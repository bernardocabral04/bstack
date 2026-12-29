import Foundation
import Testing

@testable import CPAQuotasKit

// A reposição posta à prova com todas as misturas: uma mudança de prioridades
// em duas contas, em que cada escrita é aceite, recusada ou fica sem resposta, e
// em que, mesmo antes dela, a conta fica como está, sai do pool, é mudada por
// outra pessoa ou fica com o `name` repetido, com a reposição a passar ou a
// ser recusada. Para cada mistura confere-se o que
// o resultado diz contra o que o falso da API de gestão ficou a ter. Só se repõe
// o campo que a verificação mostra com o valor pedido: o de outra pessoa fica
// (ADR 0021).

/// O que acontece à conta mesmo antes da sua escrita.
enum MatrixEvent: CaseIterable, Sendable {
    case nothing, vanishes, changedByOther, duplicated
}

/// O que o pool faz à escrita da conta.
enum MatrixWrite: CaseIterable, Sendable {
    case accepted, refused, appliedWithoutAnswer, droppedWithoutAnswer
}

struct MatrixCase: Sendable, CustomTestStringConvertible {
    let events: [MatrixEvent]
    let writes: [MatrixWrite]
    /// O pool recusa as escritas da reposição.
    let refusesRestores: Bool

    var testDescription: String {
        "dora \(events[0])/\(writes[0]), walter \(events[1])/\(writes[1])\(refusesRestores ? ", restore refused" : "")"
    }

    static let all: [MatrixCase] = MatrixEvent.allCases.flatMap { first in
        MatrixEvent.allCases.flatMap { second in
            MatrixWrite.allCases.flatMap { one in
                MatrixWrite.allCases.flatMap { two in
                    [false, true].map { MatrixCase(events: [first, second], writes: [one, two], refusesRestores: $0) }
                }
            }
        }
    }
}

@MainActor
@Suite("A reposição, com todas as misturas de contas aceites, recusadas, saídas e mudadas por outros")
struct RestoreMatrixTests {
    /// As duas contas, pela ordem em que se escrevem: o que tinham e o que se pede.
    private static let accounts: [(email: String, name: String, original: Int, requested: Int)] = [
        ("dora@example.org", "claude-dora@example.org", 1, 2),
        ("walter@example.com", "claude-walter@example.com", 2, 1),
    ]

    /// O valor que outra pessoa põe na conta.
    private static let othersValue = 8

    @Test("O resultado nunca diz mais nem menos do que o pool ficou a ter", arguments: MatrixCase.all)
    func theOutcomeMatchesThePool(mix: MatrixCase) async throws {
        let bench = DriverBench()
        bench.slot.action = .changePriorities
        bench.slot.changes = { _ in
            Self.accounts.map { RequestedChange(CredentialName($0.name), priority: $0.requested) }
        }
        for (place, account) in Self.accounts.enumerated() {
            let (event, write) = (mix.events[place], mix.writes[place])
            let (email, name, original) = (account.email, account.name, account.original)
            // Só a escrita da ação: a que pede o valor novo.
            let requested = account.requested
            let others = Self.othersValue
            bench.api.before({
                $0.fields?["name"] == AnyHashable(name) && $0.fields?["priority"] == AnyHashable(requested)
            }) { api in
                switch event {
                case .nothing: break
                case .vanishes: api.remove(email, from: .work)
                case .changedByOther: api.change(email, in: .work) { $0.priority = others }
                case .duplicated: api.add(FakeCredential(email, priority: original), to: .work)
                }
                // Uma conta que saiu leva sempre um 404.
                guard event != .vanishes else { return }
                switch write {
                case .accepted: break
                case .refused: api.nextWrites(.refuse(status: 500))
                case .appliedWithoutAnswer: api.nextWrites(.applyWithoutAnswer)
                case .droppedWithoutAnswer: api.nextWrites(.dropWithoutAnswer)
                }
            }
        }

        if mix.refusesRestores {
            for account in Self.accounts {
                let (name, original) = (account.name, account.original)
                bench.api.before({
                    $0.fields?["name"] == AnyHashable(name) && $0.fields?["priority"] == AnyHashable(original)
                }) { $0.nextWrites(.refuse(status: 500)) }
            }
        }

        try await bench.runToTheEnd(.changePriorities)

        // O que cada escrita deu, pelo que o teste mandou fazer.
        let firstAccepted = mix.events[0] != .vanishes && mix.writes[0] == .accepted
        let sent = [true, firstAccepted]
        func knownRefused(_ place: Int) -> Bool {
            !sent[place] || mix.events[place] == .vanishes || mix.writes[place] == .refused
        }
        /// A conta é uma só credencial, com o valor dado.
        func has(_ place: Int, _ value: Int) -> Bool {
            let found = bench.api.credentials(Self.accounts[place].email, in: .work)
            return found.count == 1 && found[0].priority == value
        }
        /// Outra pessoa mudou a conta e a escrita da ação, enviada, não a
        /// alterou: a conta tem o valor dessa pessoa, e fica com ele.
        func keepsOthersValue(_ place: Int) -> Bool {
            sent[place] && mix.events[place] == .changedByOther
                && (mix.writes[place] == .refused || mix.writes[place] == .droppedWithoutAnswer)
        }
        /// Das que guardam o valor de outra pessoa, a que a app deixa como está
        /// sem saber se a sua escrita foi aplicada (ADR 0021): uma recusada
        /// sabe-se que não mudou nada.
        func leftByTheApp(_ place: Int) -> Bool {
            keepsOthersValue(place) && mix.writes[place] == .droppedWithoutAnswer
        }
        /// A conta está como a ação a encontrou, a ação não lhe tocou, ou outra
        /// pessoa mudou-a e ficou como está.
        func isBack(_ place: Int) -> Bool {
            knownRefused(place) || has(place, Self.accounts[place].original)
                || (leftByTheApp(place) && has(place, Self.othersValue))
        }
        /// Uma escrita enviada ficou sem resposta.
        let unanswered = Self.accounts.indices.contains {
            sent[$0] && mix.events[$0] != .vanishes
                && (mix.writes[$0] == .appliedWithoutAnswer || mix.writes[$0] == .droppedWithoutAnswer)
        }

        // As escritas depois das da ação são as da reposição: nunca numa conta
        // cuja escrita se sabe recusada ou que não chegou a sair.
        let actionWrites = sent.count { $0 }
        for restore in bench.api.actionRequests.dropFirst(actionWrites) {
            let place = try #require(Self.accounts.firstIndex { AnyHashable($0.name) == restore.fields?["name"] })
            #expect(!knownRefused(place), "repôs uma conta recusada")
            #expect(restore.fields?["priority"] == AnyHashable(Self.accounts[place].original))
        }
        // O que outra pessoa mudou numa conta em que a escrita da ação não mudou
        // nada fica: a app não escreve por cima (ADR 0021). (Sem a escrita da
        // conta sair, também nada lhe acontece antes dela.)
        for place in Self.accounts.indices where keepsOthersValue(place) {
            #expect(has(place, Self.othersValue), "perdeu-se a mudança de outra pessoa")
        }

        let restores = bench.api.actionRequests.count - actionWrites
        /// A conta ainda é uma só credencial do pool.
        func isSingle(_ place: Int) -> Bool {
            bench.api.credentials(Self.accounts[place].email, in: .work).count == 1
        }

        let kind = bench.slot.outcomes.first?.kind
        if bench.stop != nil {
            // A paragem diz que nada foi aplicado: nem escrita por repor, nem reposição feita.
            #expect(Self.accounts.indices.allSatisfy(isBack), "parou com uma escrita por repor")
            #expect(restores == 0, "parou depois de repor")
            #expect(bench.log.outcomes == [.notApplied])
        } else {
            switch try #require(kind) {
            case .done:
                #expect(Self.accounts.indices.allSatisfy { has($0, Self.accounts[$0].requested) })
                #expect(restores == 0)
            case .notApplied:
                #expect(Self.accounts.indices.allSatisfy(isBack), "disse não feito com uma escrita por repor")
                #expect(restores == 0, "disse que nada mudou depois de repor")
                #expect(!unanswered, "disse que nada mudou depois de uma escrita sem resposta")
                #expect(!Self.accounts.indices.contains(where: leftByTheApp), "não disse que deixou uma conta")
            case .restored:
                #expect(Self.accounts.indices.allSatisfy(isBack), "disse reposto com uma escrita por repor")
                #expect(restores > 0, "disse reposto sem repor nada")
            case .leftAsIs:
                let outcome = try #require(bench.slot.outcomes.first)
                #expect(Self.accounts.indices.allSatisfy(isBack), "deixou como está com uma escrita por repor")
                #expect(!outcome.leftAsIs.isEmpty)
                // Cada conta deixada como está tem o valor de outra pessoa.
                for left in outcome.leftAsIs {
                    let place = try #require(Self.accounts.firstIndex { $0.name == left.credentialName.value })
                    #expect(leftByTheApp(place) && has(place, Self.othersValue), "deixou uma conta da ação")
                }
            case .mayStillBeApplied:
                #expect(Self.accounts.indices.allSatisfy(isBack), "disse que ainda pode mudar com uma escrita por repor")
                #expect(unanswered, "disse que ainda pode mudar sem uma escrita sem resposta")
            case .notVerified:
                Issue.record("o pool alvo responde sempre à verificação nesta matriz")
            case .notRestored:
                #expect(!Self.accounts.indices.allSatisfy(isBack), "octógono sem nada por repor")
                // Com o pool a aceitar as reposições, só fica por repor uma
                // conta que deixou de ser uma só credencial.
                if !mix.refusesRestores {
                    #expect(
                        Self.accounts.indices.contains { !knownRefused($0) && !isSingle($0) },
                        "não repôs uma conta que podia repor")
                }
            }
            #expect(bench.log.outcomes.count == 1)
        }
        // Com o pool a aceitar as reposições, toda a conta que a ação pode ter
        // alterado e que ainda tem alvo acaba como estava, salvo na ação feita.
        if !mix.refusesRestores, kind != .done {
            for place in Self.accounts.indices where !knownRefused(place) && !leftByTheApp(place) && isSingle(place) {
                #expect(has(place, Self.accounts[place].original), "ficou uma conta por repor")
            }
        }
    }
}
