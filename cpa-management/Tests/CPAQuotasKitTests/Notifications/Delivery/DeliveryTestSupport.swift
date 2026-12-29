import Foundation
import Synchronization
import Testing

@testable import CPAQuotasKit

// O que os testes da entrega dos avisos partilham: a pasta falsa da app e a
// entrega falsa. Nenhum teste envia uma notificação verdadeira nem escreve na
// pasta real da app.

/// Corre o teste com uma pasta falsa da app, que ainda não existe, e apaga-a no fim.
@MainActor
func withFakeAppFolder<Value>(_ body: @MainActor (URL) async throws -> Value) async throws -> Value {
    let folder = FileManager.default.temporaryDirectory
        .appendingPathComponent("cpa-quotas-notification-tests-\(UUID().uuidString)", isDirectory: true)
        .appendingPathComponent("CPA Quotas", isDirectory: true)
    defer { try? FileManager.default.removeItem(at: folder.deletingLastPathComponent()) }
    return try await body(folder)
}

/// A mesma pasta falsa, para um teste que não espera por nada.
func withFakeAppFolder(_ body: (URL) throws -> Void) throws {
    let folder = FileManager.default.temporaryDirectory
        .appendingPathComponent("cpa-quotas-notification-tests-\(UUID().uuidString)", isDirectory: true)
        .appendingPathComponent("CPA Quotas", isDirectory: true)
    defer { try? FileManager.default.removeItem(at: folder.deletingLastPathComponent()) }
    try body(folder)
}

/// A entrega falsa: faz de Notification Center. Guarda os avisos entregues, que
/// sobrevivem a um «reinício» da app quando o teste a passa de uma app à seguinte,
/// e tudo o que lhe pediram, pela ordem.
final class FakeNotificationDelivery: NotificationDelivery {
    enum Call: Equatable {
        case authorization
        case requestAuthorization
        case deliver(String)
        case withdraw([String])
    }

    private struct State {
        var authorization: NotificationAuthorization
        /// O que o utilizador responde ao pedido de autorização.
        var answer: Bool
        var delivered: [AppNotification] = []
        var calls: [Call] = []
        /// Chamado a meio de cada envio, antes de o aviso ficar entregue.
        var onDeliver: (@Sendable () -> Void)?
        /// O pedido de autorização fica no ecrã, sem resposta, até `answerRequest()`.
        var requestHeld = false
        var waitingForAnswer: [CheckedContinuation<Void, Never>] = []
    }

    private let state: Mutex<State>

    init(authorization: NotificationAuthorization = .authorized, answer: Bool = true) {
        state = Mutex(State(authorization: authorization, answer: answer))
    }

    /// O que está no Notification Center, pela ordem em que chegou.
    var delivered: [AppNotification] { state.withLock { $0.delivered } }
    var calls: [Call] { state.withLock { $0.calls } }

    /// Quantas vezes a app pediu a autorização.
    var requestCount: Int { calls.count { $0 == .requestAuthorization } }

    /// O utilizador muda a autorização nas Definições.
    func set(_ authorization: NotificationAuthorization) {
        state.withLock { $0.authorization = authorization }
    }

    func onDeliver(_ action: @escaping @Sendable () -> Void) {
        state.withLock { $0.onDeliver = action }
    }

    /// Esquece o que lhe pediram, sem tirar nada do Notification Center.
    func forgetCalls() {
        state.withLock { $0.calls = [] }
    }

    func authorization() async -> NotificationAuthorization {
        state.withLock { state in
            state.calls.append(.authorization)
            return state.authorization
        }
    }

    /// O utilizador deixa o pedido de autorização no ecrã, sem responder.
    func holdRequest() {
        state.withLock { $0.requestHeld = true }
    }

    /// O utilizador responde ao pedido que estava no ecrã.
    func answerRequest() {
        let waiting = state.withLock { state in
            state.requestHeld = false
            defer { state.waitingForAnswer = [] }
            return state.waitingForAnswer
        }
        for continuation in waiting { continuation.resume() }
    }

    func requestAuthorization() async -> Bool {
        state.withLock { $0.calls.append(.requestAuthorization) }
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            let held = state.withLock { state in
                if state.requestHeld { state.waitingForAnswer.append(continuation) }
                return state.requestHeld
            }
            if !held { continuation.resume() }
        }
        return state.withLock { state in
            // O macOS só mostra o pedido uma vez; depois responde com o que ficou.
            if state.authorization == .notDetermined {
                state.authorization = state.answer ? .authorized : .denied
            }
            return state.authorization == .authorized
        }
    }

    func deliver(_ notification: AppNotification) async throws {
        let onDeliver = state.withLock { state in
            state.calls.append(.deliver(notification.identifier))
            return state.onDeliver
        }
        onDeliver?()
        try state.withLock { state in
            // Sem autorização o macOS recusa o aviso.
            guard state.authorization == .authorized else { throw FakeDeliveryError.notAllowed }
            // Um aviso com o identificador de outro já entregue substitui-o.
            state.delivered.removeAll { $0.identifier == notification.identifier }
            state.delivered.append(notification)
        }
    }

    func withdraw(identifiers: [String]) async {
        state.withLock { state in
            state.calls.append(.withdraw(identifiers))
            state.delivered.removeAll { identifiers.contains($0.identifier) }
        }
    }

    func deliveredIdentifiers() async -> [String] {
        state.withLock { $0.delivered.map(\.identifier) }
    }
}

enum FakeDeliveryError: Error {
    case notAllowed
}
