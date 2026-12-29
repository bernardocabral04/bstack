import Observation
import SwiftUI

/// A confirmação de «Copy Summary»: depois de copiar, o rodapé diz «Summary
/// copied» no lugar de «Updated …», durante o tempo que o contrato de aspeto dá.
/// É do rodapé; o menu de comandos recebe-a dele e só a avisa da cópia.
@MainActor
@Observable
final class SummaryCopyConfirmation {
    /// O que o rodapé diz enquanto confirma a cópia.
    static let text = "Summary copied"

    /// O rodapé está a confirmar uma cópia.
    private(set) var isShown = false

    @ObservationIgnored private var hiding: Task<Void, Never>?

    /// O resumo foi copiado. Uma cópia nova a meio recomeça a contagem.
    func confirm() {
        hiding?.cancel()
        isShown = true
        hiding = Task { [weak self] in
            do { try await Task.sleep(for: .seconds(Motion.SummaryCopied.stay)) } catch { return }
            self?.isShown = false
        }
    }
}
