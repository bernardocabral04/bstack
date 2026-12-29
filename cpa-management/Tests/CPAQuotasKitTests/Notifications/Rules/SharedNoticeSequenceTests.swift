import Foundation
import Testing

@testable import CPAQuotasKit

// Sequências ao acaso de consultas sobre uma conta partilhada nos três pools,
// comparadas com um modelo escrito à parte: em cada pool, que aviso nomeia a
// situação. O que tem de bater é o conjunto dos avisos entregues depois de cada
// consulta: um aviso fica enquanto nomear uma situação em curso, e só enquanto.

/// O que uma consulta mostra de um pool.
private enum Seen: CaseIterable {
    /// A situação está em curso.
    case inCourse
    /// O pool foi lido por inteiro e a situação não está.
    case over
    /// O pool foi lido por inteiro e a conta já não está nele.
    case gone
    /// O pool ficou sem acesso: não confirma nem acaba nada.
    case unread
}

/// O modelo: o que se espera de cada pool, sem hashes nem memória.
private struct Model {
    enum State: Equatable {
        case none
        case seenOnce
        /// Avisada, nomeada no aviso que leva o identificador do pool dado.
        case named(by: Pool)
        /// Uma pausa que deixou de vir: não volta a avisar até à hora anunciada.
        /// Se o aviso que a nomeava continuar entregue, volta a ser nomeada nele.
        case quiet(namedBy: Pool?)
    }

    /// As pausas lembram-se até à hora anunciada; a reautenticação não.
    let remembers: Bool
    var states: [Pool: State] = [:]
    /// Os avisos entregues, pelo pool que lhes deu o identificador.
    var delivered: Set<Pool> = []

    /// Aplica uma consulta, e devolve os pools que cada aviso novo nomeia.
    mutating func apply(_ seen: [Pool: Seen]) -> [[Pool]] {
        var confirmed: [Pool] = []
        for pool in Pool.allCases {
            let state = states[pool] ?? .none
            switch (seen[pool]!, state) {
            case (.unread, _):
                break
            case (.inCourse, .none):
                // O aviso que leva o identificador deste pool continua entregue: cobre-o outra vez.
                states[pool] = delivered.contains(pool) ? .named(by: pool) : .seenOnce
            case (.inCourse, .seenOnce):
                confirmed.append(pool)
            case (.inCourse, .quiet(let holder?)):
                states[pool] = .named(by: holder)
            case (.inCourse, .named), (.inCourse, .quiet(namedBy: nil)):
                break
            case (.over, .named(let holder)), (.gone, .named(let holder)):
                states[pool] = remembers ? .quiet(namedBy: holder) : State.none
            case (.over, .seenOnce), (.gone, .seenOnce):
                states[pool] = State.none
            case (.over, _), (.gone, _):
                break
            }
        }
        // As que se confirmam na mesma consulta têm um só aviso, do primeiro pool.
        if let holder = confirmed.first {
            for pool in confirmed { states[pool] = .named(by: holder) }
            delivered.insert(holder)
        }
        // Um aviso sai quando já não nomeia nenhuma situação em curso.
        for holder in delivered where !states.values.contains(.named(by: holder)) {
            delivered.remove(holder)
            for (pool, state) in states where state == .quiet(namedBy: holder) {
                states[pool] = .quiet(namedBy: nil)
            }
            // O pool do aviso, se já tinha acabado, fica como qualquer situação acabada.
            if states[holder] == State.none, remembers { states[holder] = .quiet(namedBy: nil) }
        }
        return confirmed.isEmpty ? [] : [confirmed]
    }
}

/// Um gerador de números determinístico: as sequências são sempre as mesmas.
private struct SplitMix64: RandomNumberGenerator {
    var state: UInt64

    mutating func next() -> UInt64 {
        state &+= 0x9E37_79B9_7F4A_7C15
        var z = state
        z = (z ^ (z >> 30)) &* 0xBF58_476D_1CE4_E5B9
        z = (z ^ (z >> 27)) &* 0x94D0_49BB_1331_11EB
        return z ^ (z >> 31)
    }
}

@Suite("Avisos: a conta partilhada em sequências ao acaso")
struct SharedNoticeSequenceTests {
    private static let address = "c…@example.com"
    /// A hora de fim anunciada das pausas: depois de todas as consultas de uma sequência.
    private static let pauseEnd = queryNow.addingTimeInterval(day)

    private func refresh(_ seen: [Pool: Seen], pauses: Bool) -> Refresh {
        var reads: [Pool: PoolRead] = [:]
        for pool in Pool.allCases {
            let inCourse = seen[pool] == .inCourse
            let shared = account(
                Self.address, pool: pool, provider: .codex,
                state: !pauses && inCourse ? .tokenExpired : .active,
                pauses: pauses && inCourse ? [ModelPause(model: "gpt-codex", until: Self.pauseEnd, httpStatus: 429)] : [])
            switch seen[pool]! {
            case .inCourse, .over: reads[pool] = .read(listing(pool, shared))
            case .gone: reads[pool] = .read(listing(pool))
            case .unread: reads[pool] = .noAccess(.keyRejected)
            }
        }
        // Com os três sem acesso não há consulta bem-sucedida.
        if seen.values.allSatisfy({ $0 == .unread }) { return noPoolAnswered }
        return .succeeded(reads: reads)
    }

    @Test("Os avisos entregues são sempre os que ainda nomeiam uma situação em curso", arguments: [false, true])
    func randomSequences(pauses: Bool) {
        var generator = SplitMix64(state: pauses ? 14 : 41)
        for sequence in 1...500 {
            var run = SituationRun()
            var model = Model(remembers: pauses)
            // Os avisos entregues, com o pool que deu o identificador a cada um.
            var delivered: [SituationHash: Pool] = [:]
            var steps: [[Pool: Seen]] = []
            for _ in 1...14 {
                var seen: [Pool: Seen] = [:]
                // Em curso e acabada pesam mais do que sair do pool ou ficar por ler.
                for pool in Pool.allCases {
                    seen[pool] = [Seen.inCourse, .inCourse, .inCourse, .over, .over, .gone, .unread].randomElement(using: &generator)!
                }
                steps.append(seen)
                let failed = seen.values.allSatisfy { $0 == .unread }
                let outcome = run.refresh(refresh(seen, pauses: pauses))
                let expectedNew = failed ? [] : model.apply(seen)

                for id in outcome.withdraw { delivered[id] = nil }
                for (situation, pools) in zip(outcome.send, outcome.namedPools) { delivered[situation.id] = pools[0] }

                guard outcome.namedPools == expectedNew, Set(delivered.values) == model.delivered,
                    delivered.count == model.delivered.count
                else {
                    Issue.record(
                        "Sequência \(sequence), consulta \(steps.count): avisos novos \(outcome.namedPools), esperados \(expectedNew); entregues \(Set(delivered.values)), esperados \(model.delivered). Consultas: \(steps)")
                    return
                }
            }
        }
    }

    @Test("Com horas de fim diferentes em cada pool, nenhum pool volta a avisar antes da hora que o aviso anterior anunciou")
    func neverBeforeTheAnnouncedEnd() {
        var generator = SplitMix64(state: 199)
        for sequence in 1...500 {
            var run = SituationRun()
            // A hora de fim anunciada pelo último aviso que nomeou cada pool.
            var announced: [Pool: Date] = [:]
            var steps: [String] = []
            for _ in 1...16 {
                let wait = TimeInterval(Int.random(in: 0...90, using: &generator)) * minute
                let now = run.now.addingTimeInterval(wait)
                var reads: [Pool: PoolRead] = [:]
                var step: [String] = []
                for pool in Pool.allCases {
                    var pauses: [ModelPause] = []
                    // Dois em cada três pools têm a pausa, cada um com a sua hora de fim.
                    if Int.random(in: 0...2, using: &generator) > 0 {
                        let ends = TimeInterval(Int.random(in: 10...240, using: &generator)) * minute
                        pauses = [ModelPause(model: "gpt-codex", until: now.addingTimeInterval(ends), httpStatus: 429)]
                        step.append("\(pool.name) +\(Int(ends / minute))")
                    }
                    reads[pool] = .read(listing(pool, account(Self.address, pool: pool, provider: .codex, pauses: pauses)))
                }
                steps.append("+\(Int(wait / minute)) min: \(step)")
                let outcome = run.refresh(.succeeded(reads: reads), after: wait)

                for situation in outcome.send {
                    guard case .modelPause(let pause, let accounts) = situation.kind else { continue }
                    for pool in accounts.map(\.pool) {
                        if let end = announced[pool], now < end {
                            Issue.record(
                                "Sequência \(sequence): \(pool.name) avisou \(Int(end.timeIntervalSince(now) / minute)) min antes da hora anunciada. Consultas: \(steps)")
                            return
                        }
                        announced[pool] = pause.until
                    }
                }
            }
        }
    }
}
