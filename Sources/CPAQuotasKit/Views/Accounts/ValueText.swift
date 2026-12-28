import SwiftUI

/// Um texto com valores, na letra de um papel: as palavras na letra do papel e
/// os valores na sua letra dos valores.
struct ValueText: View {
    let label: ValueLabel
    let role: TypeRole

    var body: some View {
        Text(attributed)
    }

    private var attributed: AttributedString {
        var text = AttributedString()
        for part in label.parts {
            switch part {
            case .words(let words):
                var piece = AttributedString(words)
                piece.font = role.font
                text.append(piece)
            case .value(let value):
                var piece = AttributedString(value)
                piece.font = role.valueFont
                text.append(piece)
            }
        }
        return text
    }
}
