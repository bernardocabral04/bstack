import Foundation
import Synchronization
import Testing

@testable import CPAQuotasKit

// Os falsos das outras costuras do condutor (o registo de alterações e a escuta
// em localhost) e um lugar de ação para os testes do caminho comum.

/// Um registo de alterações falso: guarda, por ordem, o que o condutor lhe pede.
final class FakeChangeLog: ChangeLog {
    enum Event: Equatable {
        case intent(ChangeLogEntry)
        case outcome(ChangeLogOutcome.Result, of: UUID)
    }

    private struct State {
        var events: [Event] = []
        var entries: [ChangeLogEntry] = []
        var failsToRecord = false
        var onIntent: (@Sendable () -> Void)?
    }

    private let state = Mutex(State())

    var events: [Event] { state.withLock { $0.events } }

    /// Os desfechos registados, por ordem.
    var outcomes: [ChangeLogOutcome.Result] {
        events.compactMap { if case .outcome(let result, _) = $0 { result } else { nil } }
    }

    var intents: [ChangeLogEntry] {
        events.compactMap { if case .intent(let entry) = $0 { entry } else { nil } }
    }

    /// O registo deixa de conseguir escrever.
    func failToRecord() {
        state.withLock { $0.failsToRecord = true }
    }

    /// Corre quando uma intenção é registada.
    func onIntent(_ run: @escaping @Sendable () -> Void) {
        state.withLock { $0.onIntent = run }
    }

    func record(_ entry: ChangeLogEntry) throws {
        let onIntent = try state.withLock { state in
            if state.failsToRecord { throw CocoaError(.fileWriteNoPermission) }
            state.events.append(.intent(entry))
            state.entries.append(entry)
            return state.onIntent
        }
        onIntent?()
    }

    func recordOutcome(_ outcome: ChangeLogOutcome, of id: ChangeLogEntry.ID) throws {
        try state.withLock { state in
            guard let index = state.entries.lastIndex(where: { $0.id == id }) else { throw ChangeLogError.unknownEntry }
            state.entries[index].outcome = outcome
            state.events.append(.outcome(outcome.result, of: id))
        }
    }

    func entries() throws -> [ChangeLogEntry] { state.withLock { $0.entries } }
}

/// Uma escuta em localhost falsa: não abre porta nenhuma. O teste diz-lhe se a
/// porta está ocupada e com que endereço o browser volta.
final class FakeLoopbackListener: LoopbackListener {
    private struct State {
        var portsInUse: Set<Int> = []
        var listening: [Int] = []
        var stopped: [Int] = []
        var returns: [URL] = []
        var waiting: [CheckedContinuation<URL?, Never>] = []
    }

    private let state = Mutex(State())

    /// As portas em que alguém pediu para escutar, por ordem.
    var listenedPorts: [Int] { state.withLock { $0.listening } }
    /// As portas cuja escuta foi parada.
    var stoppedPorts: [Int] { state.withLock { $0.stopped } }

    func occupy(_ port: Int) {
        state.withLock { _ = $0.portsInUse.insert(port) }
    }

    /// O browser volta com este endereço.
    func browserReturns(to url: URL) {
        let waiting = state.withLock { state -> CheckedContinuation<URL?, Never>? in
            guard !state.waiting.isEmpty else {
                state.returns.append(url)
                return nil
            }
            return state.waiting.removeFirst()
        }
        waiting?.resume(returning: url)
    }

    func listen(on port: Int) async throws(LoopbackListenerFailure) -> any LoopbackReturn {
        let inUse = state.withLock { state in
            if state.portsInUse.contains(port) { return true }
            state.listening.append(port)
            return false
        }
        if inUse { throw .portInUse }
        return Return(listener: self, port: port)
    }

    private struct Return: LoopbackReturn {
        let listener: FakeLoopbackListener
        let port: Int

        func next() async -> URL? {
            await withCheckedContinuation { continuation in
                let ready = listener.state.withLock { state -> URL?? in
                    if state.stopped.contains(port) { return .some(nil) }
                    if !state.returns.isEmpty { return .some(state.returns.removeFirst()) }
                    state.waiting.append(continuation)
                    return nil
                }
                if let ready { continuation.resume(returning: ready) }
            }
        }

        func stop() async {
            let waiting = listener.state.withLock { state in
                state.stopped.append(port)
                defer { state.waiting = [] }
                return state.waiting
            }
            for continuation in waiting { continuation.resume(returning: nil) }
        }
    }
}

/// O ecrã do lugar dos testes: a confirmação, sem aspeto.
@MainActor
final class ProbeModel: ActionSlotModel {
    private var waiting: CheckedContinuation<Bool, Never>?
    private var answered: Bool?

    /// O gesto de confirmar.
    func confirm() { answer(true) }

    func cancel() { answer(false) }

    private func answer(_ confirmed: Bool) {
        if let waiting {
            self.waiting = nil
            waiting.resume(returning: confirmed)
        } else {
            answered = confirmed
        }
    }

    /// Espera pelo gesto: `true` quando o utilizador confirma.
    func gesture() async -> Bool {
        if let answered {
            self.answered = nil
            return answered
        }
        return await withCheckedContinuation { waiting = $0 }
    }
}

/// Um lugar de ação para os testes: mostra uma confirmação, espera pelo gesto e
/// pede ao caminho comum a alteração que o teste lhe deu. Por omissão desativa
/// a conta do gesto.
@MainActor
final class ProbeSlot: ActionSlot {
    var commands: Set<AccountCommand> = [.disable, .enable, .changePriorities, .reauthenticate]

    /// A alteração a pedir, pelo que a ação tem à hora da confirmação.
    var changes: @MainActor (ActionRun) -> [RequestedChange] = { run in
        [RequestedChange(run.account.credentialName, disabled: true)]
    }
    var action = ChangeLogAction.disable
    /// O resultado oferece «Try Again».
    var offersTryAgain = false

    /// As confirmações mostradas, por ordem.
    private(set) var confirmations: [ProbeModel] = []
    /// O que a ação tinha a cada confirmação.
    private(set) var shown: [(account: Account, listing: PoolListing, unreadPools: [Pool], isStillOffered: Bool)] = []
    private(set) var outcomes: [ChangeOutcome] = []
    private(set) var runs: [ActionRun] = []

    func run(_ command: AccountCommand, in run: ActionRun) async -> ActionEnd {
        runs.append(run)
        while true {
            let model = ProbeModel()
            confirmations.append(model)
            shown.append((run.account, run.listing, run.unreadPools, run.isStillOffered))
            run.show(model)
            guard await model.gesture() else { return .closed }
            let plan = ChangePlan(
                action: action, title: "Probe title", writingStep: "Probing…", changes: changes(run))
            switch await run.apply(plan) {
            case .review: continue
            case .closed: return .closed
            case .stopped(let stop): return .stopped(stop)
            case .finished(let outcome):
                outcomes.append(outcome)
                return .result(
                    ActionResult(mark: .done, title: "Probe result", body: "", offersTryAgain: offersTryAgain))
            }
        }
    }
}

/// O que um teste do condutor tem à mão: o falso da API de gestão, a loja sobre
/// o mesmo leitor, o registo falso, o lugar dos testes e o condutor.
@MainActor
struct DriverBench {
    let api: ManagementAPIFake
    let keychain: FakeKeychain
    let clock: FakeClock
    /// O leitor da loja: o condutor escreve pelo mesmo.
    let reader: ManagementReader
    let store: StateStore
    let log: FakeChangeLog
    let listener: FakeLoopbackListener
    let slot: ProbeSlot
    let driver: ActionDriver
    private let initial: [Pool: [FakeCredential]]

    /// Três pools fictícios. O Work tem duas contas Claude e uma Codex; a Codex
    /// é partilhada com o Personal.
    static let pools: [Pool: [FakeCredential]] = [
        .personal: [FakeCredential("ana@example.com"), FakeCredential("carla@example.com", provider: "codex", priority: nil)],
        .work: [
            FakeCredential("walter@example.com", priority: 2),
            FakeCredential("dora@example.org", priority: 1),
            FakeCredential("carla@example.com", provider: "codex", priority: nil),
        ],
        .studio: [FakeCredential("kim@example.org")],
    ]

    init(
        _ pools: [Pool: [FakeCredential]] = DriverBench.pools,
        keychain: FakeKeychain = FakeKeychain(),
        storeReader: (ManagementReader) -> any PoolReader = { $0 }
    ) {
        api = ManagementAPIFake(pools)
        initial = pools
        self.keychain = keychain
        clock = FakeClock()
        reader = ManagementReader(transport: api, keychain: keychain)
        store = StateStore(reader: storeReader(reader), clock: clock)
        log = FakeChangeLog()
        listener = FakeLoopbackListener()
        slot = ProbeSlot()
        driver = ActionDriver(
            store: store,
            seams: ActionSeams(reader: reader, clock: clock, changeLog: log, listener: listener),
            slots: ActionSlots([slot]))
    }

    /// A conta com o endereço dado, como a primeira leitura a daria: é sobre
    /// uma conta assim que o gesto nasce.
    func account(_ email: String = "walter@example.com", in pool: Pool = .work) async throws -> Account {
        let attempt = await ManagementReader(transport: ManagementAPIFake(initial), keychain: FakeKeychain())
            .read(pool, at: clock.now)
        return try #require(attempt.listing?.accounts.first { $0.credentialName.value.hasSuffix(email) })
    }

    /// Espera pela confirmação número `count` do lugar dos testes.
    func confirmation(_ count: Int = 1, sourceLocation: SourceLocation = #_sourceLocation) async -> ProbeModel? {
        await eventually("a confirmação \(count) aparece", sourceLocation: sourceLocation) {
            slot.confirmations.count >= count
        }
        return slot.confirmations.count >= count ? slot.confirmations[count - 1] : nil
    }

    /// Espera até a janela mostrar o fim da ação: um resultado ou uma paragem.
    func end(sourceLocation: SourceLocation = #_sourceLocation) async {
        await eventually("a ação acaba", sourceLocation: sourceLocation) {
            switch driver.phase {
            case .result, .stopped: true
            default: false
            }
        }
    }

    /// O gesto, a confirmação e a espera pelo fim: uma ação inteira.
    func runToTheEnd(_ command: AccountCommand = .disable, on email: String = "walter@example.com") async throws {
        driver.start(command, on: try await account(email))
        await confirmation()?.confirm()
        await end()
    }

    var stop: ActionStop? {
        if case .stopped(let stop) = driver.phase { stop } else { nil }
    }
}

extension ManagementRequest {
    /// Os campos do corpo, em JSON.
    var fields: [String: AnyHashable]? {
        body.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: AnyHashable] }
    }

    var isListing: Bool { path == ManagementAPIFake.listingPath }
}
