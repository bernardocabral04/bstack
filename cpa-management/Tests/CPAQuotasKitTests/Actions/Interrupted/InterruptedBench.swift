import Foundation
import Testing

@testable import CPAQuotasKit

/// O que um teste da ação interrompida tem à mão: o banco do condutor, com o
/// falso da API de gestão e o registo de alterações falso, e uma intenção sem
/// desfecho deixada no registo por uma app que fechou a meio.
@MainActor
struct InterruptedBench {
    let bench: DriverBench
    /// O condutor da app aberta: o do banco, ou o de uma app aberta outra vez.
    let driver: ActionDriver

    init(_ pools: [Pool: [FakeCredential]] = DriverBench.pools) {
        bench = DriverBench(pools)
        driver = bench.driver
    }

    private init(bench: DriverBench, driver: ActionDriver) {
        self.bench = bench
        self.driver = driver
    }

    /// A app aberta outra vez: uma loja e um condutor novos, sobre o mesmo pool
    /// e o mesmo registo de alterações.
    func reopened() -> InterruptedBench {
        let reader = ManagementReader(transport: bench.api, keychain: bench.keychain)
        let driver = ActionDriver(
            store: StateStore(reader: reader, clock: bench.clock),
            seams: ActionSeams(reader: reader, clock: bench.clock, changeLog: bench.log, listener: nil))
        return InterruptedBench(bench: bench, driver: driver)
    }

    var api: ManagementAPIFake { bench.api }
    var log: FakeChangeLog { bench.log }

    /// Deixa no registo a intenção de uma ação, no Work por omissão, como o
    /// condutor a escreveria antes do primeiro pedido de escrita, e nenhum desfecho.
    /// - Parameter changes: o que a ação pedia a cada conta, pela ordem da escrita.
    @discardableResult
    func intent(
        _ action: ChangeLogAction, _ changes: [(email: String, after: ChangeLogFields)],
        in pool: Pool = .work, minutesAgo: Double = 2
    ) async throws -> ChangeLogEntry {
        var accounts: [ChangeLogAccount] = []
        for change in changes {
            accounts.append(ChangeLogAccount(try await bench.account(change.email, in: pool), after: change.after))
        }
        let entry = ChangeLogEntry(
            id: UUID(), time: bench.clock.now.addingTimeInterval(-minutesAgo * 60), pool: pool, provider: .claude,
            action: action, accounts: accounts)
        try log.record(entry)
        return entry
    }

    /// A ação interrompida que a janela mostra.
    var interrupted: InterruptedAction? {
        if case .interrupted(let action) = driver.phase { action } else { nil }
    }

    /// Espera até a janela mostrar a ação interrompida.
    func shown(sourceLocation: SourceLocation = #_sourceLocation) async -> InterruptedAction? {
        await eventually("a janela mostra a ação interrompida", sourceLocation: sourceLocation) {
            interrupted != nil
        }
        return interrupted
    }

    /// A ação interrompida cujo pool alvo a app não conseguiu ler ao arrancar.
    var notRead: InterruptedActionNotRead? {
        if case .interruptedNotRead(let action) = driver.phase { action } else { nil }
    }

    /// Espera até a janela dizer que não leu o pool alvo da ação interrompida.
    func shownNotRead(sourceLocation: SourceLocation = #_sourceLocation) async -> InterruptedActionNotRead? {
        await eventually("a janela diz que não leu o pool alvo", sourceLocation: sourceLocation) {
            notRead != nil
        }
        return notRead
    }

    var result: ActionResult? {
        if case .result(let result) = driver.phase { result } else { nil }
    }

    /// Os pedidos de escrita que o pool recebeu.
    var writes: [ManagementRequest] {
        api.actionRequests.filter { $0.method == .patch }
    }
}

/// As definições de região dos textos: a hora de Londres, no inverno a de UTC.
let interruptedRegion = RegionSettings(locale: Locale(identifier: "en_GB"), timeZone: TimeZone(identifier: "UTC")!)
