/// O ecrã da confirmação de desativar ou de reativar: guarda o que a janela
/// mostra e espera pelo gesto do utilizador.
///
/// Uma confirmação vale para um só gesto: depois de respondida, não volta a
/// responder, e a alteração seguinte pede uma confirmação nova.
@MainActor
public final class DisableConfirmationModel: ActionSlotModel {
    public let content: DisableConfirmation

    private var waiting: CheckedContinuation<Bool, Never>?
    private var answer: Bool?
    private var isAnswered = false

    init(_ content: DisableConfirmation) {
        self.content = content
    }

    /// «Disable» ou «Enable».
    public func confirm() { respond(true) }

    /// «Cancel», o Esc ou o fecho da janela: nada muda.
    public func cancel() { respond(false) }

    private func respond(_ confirmed: Bool) {
        guard !isAnswered else { return }
        isAnswered = true
        if let waiting {
            self.waiting = nil
            waiting.resume(returning: confirmed)
        } else {
            answer = confirmed
        }
    }

    /// Espera pelo gesto: `true` quando o utilizador confirma.
    func gesture() async -> Bool {
        if let answer { return answer }
        return await withCheckedContinuation { waiting = $0 }
    }
}
