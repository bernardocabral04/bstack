import Foundation

/// O relógio verdadeiro: a hora do Mac e a espera do sistema. Só o ponto de
/// entrada o cria; os testes trocam-no por um falso.
public struct SystemStoreClock: StoreClock {
    public init() {}

    public var now: Date { .now }

    public func sleep(for seconds: TimeInterval) async throws {
        try await Task.sleep(for: .seconds(seconds))
    }
}
