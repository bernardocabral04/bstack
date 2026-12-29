import Foundation
import Testing

@testable import CPAQuotasKit

@Suite("O separador escolhido, entre aberturas e entre arranques")
struct ChosenPoolTabTests {
    @Test("na primeira vez, sem nada guardado, abre o Personal")
    func theFirstTimeItOpensPersonal() {
        #expect(ChosenPoolTab.opening(stored: nil) == .personal)
    }

    @Test("o que se guarda de cada pool volta a dar esse pool")
    func whatIsStoredGivesThePoolBack() {
        for pool in Pool.allCases {
            #expect(ChosenPoolTab.opening(stored: ChosenPoolTab.stored(pool)) == pool)
        }
    }

    @Test("guarda-se só o nome do pool, sem nada do que a app lê")
    func onlyThePoolNameIsStored() {
        #expect(Pool.allCases.map(ChosenPoolTab.stored) == ["personal", "work", "studio"])
    }

    @Test("um valor que a app não conhece abre o Personal, sem falhar")
    func anUnknownValueOpensPersonal() {
        #expect(ChosenPoolTab.opening(stored: "") == .personal)
        #expect(ChosenPoolTab.opening(stored: "Work") == .personal)
        #expect(ChosenPoolTab.opening(stored: "staging") == .personal)
    }

    @Test("An absent selection falls back to the first configured pool")
    func configuredFallback() {
        #expect(ChosenPoolTab.opening(stored: "personal", pools: [.work, .studio]) == .work)
        #expect(ChosenPoolTab.opening(stored: "studio", pools: [.work, .studio]) == .studio)
    }

    @Test("A long name or a fourth pool uses the accessible menu")
    func overflow() {
        #expect(!PoolTabBar.usesMenu(names: ["One", "Two", "Three"]))
        #expect(PoolTabBar.usesMenu(names: ["One", "Two", "Three", "Four"]))
        #expect(PoolTabBar.usesMenu(names: ["Build-infrastructure"]))
    }

    @Test("A critical pool is visible even beyond the third column")
    func compactIcon() {
        #expect(MenuBarIcon.columns(for: []) == [.noCurrentData])
        #expect(MenuBarIcon.columns(for: [.attention]) == [.attention])
        #expect(MenuBarIcon.columns(for: [.normal, .normal, .normal, .critical]) == [.normal, .normal, .critical])
        #expect(MenuBarIcon.columns(for: [.normal, .noCurrentData, .attention, .normal, .normal, .normal])
            == [.noCurrentData, .attention, .normal])
    }
}
