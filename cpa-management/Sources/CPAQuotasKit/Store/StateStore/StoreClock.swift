import Foundation

/// A costura do relógio: a hora e a cadência da loja de estado.
public protocol StoreClock: Sendable {
    /// A hora de agora.
    var now: Date { get }

    /// Espera os segundos dados. Lança quando a tarefa que espera é cancelada.
    func sleep(for seconds: TimeInterval) async throws
}
