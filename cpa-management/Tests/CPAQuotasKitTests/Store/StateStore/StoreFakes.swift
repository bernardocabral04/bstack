import Foundation
import Synchronization
import Testing

@testable import CPAQuotasKit

// Os falsos das costuras da loja: o relógio e o leitor.

/// Um relógio falso: a hora só anda quando o teste a adianta.
final class FakeClock: StoreClock {
    private struct Sleeper {
        let id: Int
        let deadline: Date
        let continuation: CheckedContinuation<Void, any Error>
    }

    private struct State {
        var now: Date
        var nextID = 0
        var sleepers: [Sleeper] = []
    }

    private let state: Mutex<State>

    init(now: Date = listingNow) {
        state = Mutex(State(now: now))
    }

    var now: Date { state.withLock { $0.now } }

    /// Quantas esperas estão em curso.
    var sleeperCount: Int { state.withLock { $0.sleepers.count } }

    func sleep(for seconds: TimeInterval) async throws {
        let id = state.withLock { state in
            state.nextID += 1
            return state.nextID
        }
        try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, any Error>) in
                let cancelled = state.withLock { state in
                    if Task.isCancelled { return true }
                    state.sleepers.append(
                        Sleeper(id: id, deadline: state.now.addingTimeInterval(seconds), continuation: continuation))
                    return false
                }
                if cancelled { continuation.resume(throwing: CancellationError()) }
            }
        } onCancel: {
            let sleeper = state.withLock { state in
                state.sleepers.firstIndex { $0.id == id }.map { state.sleepers.remove(at: $0) }
            }
            sleeper?.continuation.resume(throwing: CancellationError())
        }
    }

    /// Adianta a hora e acorda as esperas que já acabaram.
    func advance(by seconds: TimeInterval) {
        let due = state.withLock { state in
            state.now = state.now.addingTimeInterval(seconds)
            let due = state.sleepers.filter { $0.deadline <= state.now }
            state.sleepers.removeAll { $0.deadline <= state.now }
            return due
        }
        for sleeper in due { sleeper.continuation.resume() }
    }
}

/// Um leitor falso: devolve o que o teste lhe deu e guarda as leituras pedidas.
final class FakeReader: PoolReader {
    enum Call: Equatable {
        case refresh(at: Date)
        case read(Pool, at: Date)
    }

    private struct State {
        var refresh: Refresh
        var calls: [Call] = []
        var held = false
        var inFlight = 0
        var maxInFlight = 0
        var waiting: [CheckedContinuation<Void, Never>] = []
    }

    private let state: Mutex<State>

    init(_ refresh: Refresh) {
        state = Mutex(State(refresh: refresh))
    }

    var calls: [Call] { state.withLock { $0.calls } }

    var refreshCount: Int {
        calls.count { if case .refresh = $0 { true } else { false } }
    }

    /// O que as leituras seguintes devolvem.
    func answer(with refresh: Refresh) {
        state.withLock { $0.refresh = refresh }
    }

    /// As leituras ficam em curso até `release()`.
    func hold() {
        state.withLock { $0.held = true }
    }

    func release() {
        let waiting = state.withLock { state in
            state.held = false
            defer { state.waiting = [] }
            return state.waiting
        }
        for continuation in waiting { continuation.resume() }
    }

    func refresh(at now: Date) async -> Refresh {
        await called(.refresh(at: now))
        return state.withLock { $0.refresh }
    }

    func read(_ pool: Pool, at now: Date) async -> PoolReadAttempt {
        await called(.read(pool, at: now))
        // A leitura de um só pool dá o que esse pool deu na consulta combinada.
        switch state.withLock({ $0.refresh }) {
        case .failed(_, let attempts): return attempts[pool]!
        case .succeeded(let reads):
            switch reads[pool]! {
            case .read(let listing): return .read(listing)
            case .partial(let listing): return .partial(listing)
            case .unreachable(let noAnswer): return .failed(noAnswer)
            case .noAccess(let reason): return .noAccess(reason)
            }
        }
    }

    /// Quantas leituras chegaram a estar em curso ao mesmo tempo.
    var maxInFlight: Int { state.withLock { $0.maxInFlight } }

    private func called(_ call: Call) async {
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            let held = state.withLock { state in
                state.calls.append(call)
                state.inFlight += 1
                state.maxInFlight = max(state.maxInFlight, state.inFlight)
                if state.held { state.waiting.append(continuation) }
                return state.held
            }
            if !held { continuation.resume() }
        }
        state.withLock { $0.inFlight -= 1 }
    }
}

// MARK: - Leituras fictícias

/// Uma conta Claude fictícia com uma medição da janela de 7 dias.
func accountWithReading(
    name: String = "claude-ana@example.com",
    provider: String = "claude",
    email: String = "ana@example.com",
    used: Double,
    observedAt: String
) -> String {
    let signals =
        provider == "claude"
        ? """
        "anthropic-ratelimit-unified-7d-utilization": "\(used / 100)", \
        "anthropic-ratelimit-unified-7d-reset": "1797854400"
        """
        : """
        "x-codex-primary-used-percent": "\(used)", "x-codex-primary-reset-at": "1797854400", \
        "x-codex-primary-window-minutes": "10080"
        """
    return accountJSON(
        name: name, provider: provider, email: email,
        replacing: ["quota": "{\"observed_at\": \"\(observedAt)\", \"signals\": {\(signals)}}"]
    )
}

/// Um pool lido com as contas dadas.
func poolRead(_ pool: Pool, _ accounts: String...) -> PoolRead {
    .read(try! listing(listingBody(accounts.joined(separator: ", ")), pool: pool))
}

/// Uma consulta com o que cada pool deu; um pool que não vem deixou de responder.
/// Com uma razão de falha, nenhum pool foi lido.
func refreshOf(_ reads: [Pool: PoolRead], failure: RefreshFailure? = nil) -> Refresh {
    if let failure { return failedRefresh(failure, [:]) }
    var all: [Pool: PoolRead] = [:]
    for pool in Pool.allCases { all[pool] = reads[pool] ?? .unreachable(.timedOut) }
    return .succeeded(reads: all)
}

/// Uma consulta falhada com o que o pedido de cada pool deu; um pool que não
/// vem ficou sem resposta em 5 s.
func failedRefresh(_ failure: RefreshFailure, _ attempts: [Pool: PoolReadAttempt]) -> Refresh {
    var all: [Pool: PoolReadAttempt] = [:]
    for pool in Pool.allCases { all[pool] = attempts[pool] ?? .failed(.timedOut) }
    return .failed(failure, attempts: all)
}

/// Uma consulta em que os três pools foram lidos, cada um com uma conta sua.
func threePoolsRead() -> Refresh {
    refreshOf([
        .personal: poolRead(.personal, accountJSON(name: "claude-ana@example.com", email: "ana@example.com")),
        .work: poolRead(.work, accountJSON(name: "claude-rui@example.com", email: "rui@example.com")),
        .studio: poolRead(.studio, accountJSON(name: "claude-eva@example.com", email: "eva@example.com")),
    ])
}

/// As percentagens de quota restante das janelas da primeira conta de um pool.
@MainActor
func readings(of pool: Pool, in store: StateStore, account: Int = 0) -> [Double] {
    store.state.pools[pool]?.lastReading?.accounts[account].windows.map(\.reading.remainingPercent) ?? []
}

// MARK: - Esperar pelo que corre noutra tarefa

/// Espera até a condição valer; falha o teste se não chegar a valer.
@MainActor
func eventually(
    _ what: Comment,
    sourceLocation: SourceLocation = #_sourceLocation,
    _ condition: @MainActor () -> Bool
) async {
    for attempt in 0..<5000 {
        if condition() { return }
        if attempt < 200 { await Task.yield() } else { try? await Task.sleep(for: .milliseconds(1)) }
    }
    Issue.record("não chegou a acontecer: \(what)", sourceLocation: sourceLocation)
}

/// Dá tempo a que corra o que estiver para correr, antes de afirmar que nada correu.
@MainActor
func settle() async {
    for _ in 0..<200 { await Task.yield() }
    try? await Task.sleep(for: .milliseconds(20))
    for _ in 0..<200 { await Task.yield() }
}
