import Foundation

@testable import CPAQuotasKit

// O que os testes das regras dos avisos partilham: uma sequência de consultas
// que leva a memória de uma para a outra, e a forma curta de escrever consultas
// fictícias. As janelas, as contas e as listagens são as de `QueryTestSupport`.

/// Uma sequência de consultas: a memória que cada uma devolve entra na seguinte,
/// e a hora avança 2 minutos por consulta, como a cadência.
struct SituationRun {
    /// A memória dos avisos. `nil` é a falta de memória.
    var memory: SituationMemory?
    var now: Date

    /// - Parameter memory: por omissão uma memória vazia: a app já passou do
    ///   ponto de partida.
    init(memory: SituationMemory? = SituationMemory(), now: Date = queryNow) {
        self.memory = memory
        self.now = now
    }

    /// Corre as regras sobre a consulta, guarda a memória nova e avança a hora.
    @discardableResult
    mutating func refresh(_ refresh: Refresh, after wait: TimeInterval = 0) -> SituationRules.Outcome {
        now = now.addingTimeInterval(wait)
        let outcome = SituationRules.apply(memory: memory, refresh: refresh, at: now)
        memory = outcome.memory
        now = now.addingTimeInterval(2 * minute)
        return outcome
    }
}

/// Uma consulta bem-sucedida. Um pool de que nada se diz foi lido, sem contas.
func consulted(_ reads: [Pool: PoolRead] = [:]) -> Refresh {
    var all: [Pool: PoolRead] = [:]
    for pool in Pool.allCases {
        all[pool] = reads[pool] ?? .read(listing(pool))
    }
    return .succeeded(reads: all)
}

/// Uma consulta bem-sucedida em que o Work foi lido com estas contas.
func workConsulted(_ accounts: Account...) -> Refresh {
    consulted([.work: .read(PoolListing(pool: .work, version: nil, accounts: accounts, unreadableAccountCount: 0))])
}

/// Uma consulta falhada: nenhum pool respondeu.
let noPoolAnswered = Refresh.failed(
    .timedOut,
    attempts: Dictionary(uniqueKeysWithValues: Pool.allCases.map { ($0, PoolReadAttempt.failed(.timedOut)) })
)

/// Uma conta Claude ativa com a janela geral de 7 dias na percentagem dada,
/// medida à hora dada.
func quotaAccount(
    _ remaining: Double,
    at now: Date,
    address: String = "a…@example.com",
    pool: Pool = .work,
    state: AccountState = .active,
    observedAgo: TimeInterval = minute,
    reset: Date = queryNow.addingTimeInterval(3 * day)
) -> Account {
    account(
        address,
        pool: pool,
        state: state,
        windows: [
            QuotaWindow(
                name: "7d",
                kind: .general,
                duration: 7 * day,
                reset: reset,
                reading: Reading(remainingPercent: remaining, observedAt: now.addingTimeInterval(-observedAgo))
            )
        ]
    )
}

extension SituationRules.Outcome {
    /// Os limiares de quota avisados nesta consulta.
    var thresholds: [QuotaThreshold] {
        send.compactMap {
            if case .quotaThreshold(let threshold, _, _) = $0.kind { threshold } else { nil }
        }
    }

    /// Os pools que cada aviso desta consulta nomeia.
    var namedPools: [[Pool]] {
        send.map { situation in
            switch situation.kind {
            case .quotaThreshold(_, _, let accounts), .reauthentication(let accounts), .modelPause(_, let accounts):
                accounts.map(\.pool)
            case .poolUnreachable(let pool):
                [pool]
            }
        }
    }
}
