import SwiftUI

/// Os símbolos SF da tabela «Símbolos»: um símbolo por significado e um
/// significado por símbolo. Um símbolo novo entra primeiro nessa tabela.
enum Symbol: String, CaseIterable, Sendable {
    /// Símbolo de nível, atenção.
    case attentionLevel = "exclamationmark.triangle.fill"
    /// Símbolo de nível, crítico.
    case criticalLevel = "exclamationmark.octagon.fill"
    /// Medição antiga, na janela e no total que a contém.
    case oldReading = "clock"
    /// Token expirado ou a precisar de nova autenticação.
    case needsReauthentication = "key.slash"
    /// Conta desativada.
    case disabledAccount = "slash.circle"
    /// Pausa por modelo.
    case modelPause = "pause.circle"
    /// Estado desconhecido.
    case unknownState = "questionmark.circle"
    /// Conta partilhada.
    case sharedAccount = "link"
    /// «Refresh Now»; roda enquanto a consulta decorre.
    case refresh = "arrow.clockwise"
    /// Subir uma conta na lista das prioridades.
    case moveUp = "arrow.up"
    /// Descer uma conta na lista das prioridades.
    case moveDown = "arrow.down"
    /// Ação feita e verificada; passo concluído na janela da ação.
    case done = "checkmark.circle.fill"
    /// Menu da conta, no fim da linha de uma conta.
    case accountMenu = "ellipsis"
    /// Avisos da app desligados, no rodapé.
    case notificationsOff = "bell.slash"
    /// Menu de comandos, no rodapé.
    case commandMenu = "ellipsis.circle"
    /// Abrir as últimas medições de uma conta que não pode servir.
    case lastReadings = "chevron.right"

    /// A cor do símbolo: o triângulo é sempre laranja, o octógono sempre vermelho
    /// e a chave cortada laranja, porque pede uma ação. Os outros não são de nível.
    var colorRole: ColorRole {
        switch self {
        case .attentionLevel, .needsReauthentication: .attention
        case .criticalLevel: .critical
        default: .noLevel
        }
    }

    /// O símbolo, na medida e no peso da tabela «Medidas».
    var image: some View {
        Image(systemName: rawValue)
            .font(.system(size: Measure.SymbolSize.pointSize, weight: Measure.SymbolSize.weight))
            .imageScale(Measure.SymbolSize.scale)
    }

    /// O que o VoiceOver lê de um símbolo que aparece sem texto ao lado. `nil`
    /// nos que têm sempre o seu estado escrito ao lado («Token expired»,
    /// «Disabled», «shared with Work»): aí lê-se esse texto, e o símbolo cala-se.
    /// O de atualizar lê-se pelo nome do seu botão, «Refresh Now».
    ///
    /// É o único sítio destas palavras, que estão na tabela «Vocabulário» do
    /// ADR 0003.
    var spokenText: String? {
        switch self {
        case .attentionLevel: "attention"
        case .criticalLevel: "critical"
        case .oldReading: "old reading"
        case .commandMenu: "Commands"
        case .accountMenu: "Account actions"
        case .lastReadings: "Last readings"
        case .moveUp: "Move up"
        case .moveDown: "Move down"
        default: nil
        }
    }

    /// O símbolo, na sua cor, numa linha que já diz o seu estado por palavras:
    /// o VoiceOver lê essas palavras, e o símbolo cala-se.
    var silentImage: some View {
        image
            .foregroundStyle(colorRole.color)
            .accessibilityHidden(true)
    }

    /// O símbolo, na sua cor, onde diz sozinho o que quer dizer: o VoiceOver
    /// lê-o pelas suas palavras.
    @ViewBuilder var spokenImage: some View {
        if let spokenText {
            image
                .foregroundStyle(colorRole.color)
                .accessibilityLabel(spokenText)
        } else {
            silentImage
        }
    }
}
