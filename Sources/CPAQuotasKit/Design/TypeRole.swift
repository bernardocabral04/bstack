import SwiftUI

/// Um papel da tabela «Letra». A letra é a do sistema: as palavras em SF Pro e os
/// valores (percentagens, horas, datas e durações) em SF Mono, com algarismos de
/// largura fixa. Onde a tabela dá mais de um peso a um papel, cada peso é um caso.
enum TypeRole: CaseIterable, Sendable {
    /// Percentagem de uma janela, com folga.
    case windowPercentage
    /// Percentagem de uma janela em atenção, crítica ou esgotada.
    case windowPercentageMarked
    /// Percentagem de uma medição antiga.
    case windowPercentageOld
    /// Conta.
    case account
    /// Conta desativada.
    case accountDisabled
    /// Total do pool.
    case poolTotal
    /// Nome do pool na faixa, nome do provider.
    case poolOrProviderName
    /// Nome da janela, reposição, marcas, notas, rodapé.
    case detail
    /// Título da janela da ação.
    case actionWindowTitle
    /// Corpo e passos da janela da ação.
    case actionWindowBody
    /// Texto da caixa de aviso na janela da ação.
    case actionWindowWarning
    /// Razão por baixo de um comando de menu apagado.
    case menuReason

    /// O tamanho, em pontos. Nenhum papel fica abaixo de 10 pt.
    var size: CGFloat {
        switch self {
        case .windowPercentage, .windowPercentageMarked, .windowPercentageOld, .actionWindowTitle: 13
        case .account, .accountDisabled, .poolTotal: 12
        case .poolOrProviderName, .detail, .actionWindowBody, .actionWindowWarning: 11
        case .menuReason: 10
        }
    }

    var weight: Font.Weight {
        switch self {
        case .actionWindowTitle: .bold
        case .windowPercentageMarked, .poolOrProviderName: .semibold
        case .windowPercentage, .account, .actionWindowWarning: .medium
        case .windowPercentageOld, .accountDisabled, .poolTotal, .detail, .actionWindowBody, .menuReason: .regular
        }
    }

    /// A letra das palavras do papel.
    var typeface: Typeface {
        switch self {
        case .windowPercentage, .windowPercentageMarked, .windowPercentageOld: .sfMono
        default: .sfPro
        }
    }

    /// A letra dos valores que o papel leva: percentagens, horas, datas e durações.
    var valueTypeface: Typeface { .sfMono }

    /// A letra das palavras, com algarismos de largura fixa.
    var font: Font { typeface.font(size: size, weight: weight) }

    /// A letra de um valor dentro deste papel.
    var valueFont: Font { valueTypeface.font(size: size, weight: weight) }
}

/// As duas letras do sistema que a app usa.
enum Typeface: Sendable {
    case sfPro
    case sfMono

    fileprivate func font(size: CGFloat, weight: Font.Weight) -> Font {
        switch self {
        case .sfPro: .system(size: size, weight: weight).monospacedDigit()
        case .sfMono: .system(size: size, weight: weight, design: .monospaced)
        }
    }
}
