import SwiftUI
import Testing

@testable import CPAQuotasKit

@Suite("Design: a letra")
struct TypeRoleTests {
    @Test("nenhum papel fica abaixo de 10 pt", arguments: TypeRole.allCases)
    func noRoleIsBelowTenPoints(role: TypeRole) {
        #expect(role.size >= 10)
    }

    @Test("os valores (percentagens, horas, datas e durações) vão em SF Mono em todos os papéis", arguments: TypeRole.allCases)
    func valuesAreSetInSFMono(role: TypeRole) {
        #expect(role.valueTypeface == .sfMono)
    }

    @Test("as palavras vão em SF Pro; só a percentagem de uma janela é toda em SF Mono", arguments: TypeRole.allCases)
    func wordsAreSetInSFPro(role: TypeRole) {
        let percentages: Set<TypeRole> = [.windowPercentage, .windowPercentageMarked, .windowPercentageOld]
        #expect(role.typeface == (percentages.contains(role) ? .sfMono : .sfPro))
    }

    @Test("os tamanhos e os pesos são os da tabela «Letra»")
    func sizesAndWeightsFollowTheTable() {
        let table: [(TypeRole, Double, Font.Weight)] = [
            (.windowPercentage, 13, .medium),
            (.windowPercentageMarked, 13, .semibold),
            (.windowPercentageOld, 13, .regular),
            (.account, 12, .medium),
            (.accountDisabled, 12, .regular),
            (.poolTotal, 12, .regular),
            (.poolOrProviderName, 11, .semibold),
            (.detail, 11, .regular),
            (.actionWindowTitle, 13, .bold),
            (.actionWindowBody, 11, .regular),
            (.actionWindowWarning, 11, .medium),
            (.menuReason, 10, .regular),
        ]
        #expect(table.count == TypeRole.allCases.count)
        for (role, size, weight) in table {
            #expect(Double(role.size) == size, "\(role)")
            #expect(role.weight == weight, "\(role)")
        }
    }
}
