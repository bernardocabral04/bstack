import SwiftUI

/// Os botões da janela da ação que podem ser o predefinido: o que o Enter
/// carrega e o que aparece como predefinido quando a janela tem o teclado (é a
/// key window). Cada fase com botões tem exatamente um.
///
/// Numa ação com efeito é sempre o que cancela ou fecha, nunca o que altera o
/// CPA, com uma só exceção: ao reautenticar, com o campo do endereço colado à
/// vista e com texto, é «Continue» (VW-7, ADR 0012, ask 21). A janela di-lo aos
/// botões pelo ambiente: cada botão diz só que botão é, e nenhum ecrã escolhe o
/// predefinido.
enum ActionButtonRole: Equatable {
    /// «Cancel»: a confirmação, a lista das prioridades, a espera do início de
    /// sessão e a recusa por o estado ter mudado.
    case cancel
    /// «Done»: o resultado, a paragem antes de escrever e a ação interrompida
    /// com o pool por ler.
    case done
    /// «Keep As Is»: a ação interrompida.
    case keepAsIs
    /// «Continue»: reautenticar, com o endereço colado.
    case `continue`

    /// O predefinido de uma fase; `nil` enquanto a ação corre, porque a janela
    /// não tem botões.
    @MainActor
    static func defaultRole(in phase: ActionPhase) -> ActionButtonRole? {
        switch phase {
        case .reading, .steps: nil
        case .slot(_, let model): defaultRole(in: model)
        case .changed: .cancel
        case .interrupted: .keepAsIs
        case .interruptedNotRead, .stopped, .result: .done
        }
    }

    /// O predefinido do ecrã que o lugar de uma ação mostra.
    @MainActor
    static func defaultRole(in model: any ActionSlotModel) -> ActionButtonRole? {
        switch model {
        // A confirmação de desativar e de reativar, e a lista das prioridades:
        // nunca o botão que altera.
        case is DisableConfirmationModel, is PrioritiesList:
            return .cancel
        case let reauthentication as ReauthenticateModel:
            return defaultRole(in: reauthentication)
        default:
            // Um lugar novo tem de dizer aqui o seu predefinido: sem ele, o seu
            // ecrã ficaria sem nenhum. Num teste ou num preview, isto pára.
            assertionFailure("O lugar \(type(of: model)) não tem predefinido na janela da ação")
            return nil
        }
    }

    /// Ao reautenticar: «Continue» com o campo à vista e texto colado, «Cancel»
    /// de resto, e nenhum enquanto se verifica.
    @MainActor
    static func defaultRole(in reauthentication: ReauthenticateModel) -> ActionButtonRole? {
        guard reauthentication.canCancel else { return nil }
        return reauthentication.continueIsDefault ? .continue : .cancel
    }
}

extension EnvironmentValues {
    /// O botão predefinido da fase que a janela da ação mostra.
    @Entry var defaultActionButtonRole: ActionButtonRole? = nil
}
