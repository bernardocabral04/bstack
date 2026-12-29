import Testing

import CPAQuotasKit

@Suite("A versão do CLIProxyAPI")
struct CPAVersionTests {
    @Test("as versões comparam-se por número, não por texto")
    func versionsCompareNumerically() {
        let minimum = CPAVersion(major: 8, minor: 0, patch: 48)

        #expect(CPAVersion(major: 8, minor: 0, patch: 9) < minimum)
        #expect(CPAVersion(major: 7, minor: 2, patch: 156) < minimum)
        #expect(CPAVersion(major: 8, minor: 1, patch: 27) > minimum)
        #expect(CPAVersion(major: 8, minor: 0, patch: 53) > minimum)
        #expect(CPAVersion(major: 8, minor: 0, patch: 48) >= minimum)
    }

    @Test("lê-se de um texto e escreve-se como veio")
    func parsesAndPrints() {
        #expect(CPAVersion("8.1.27") == CPAVersion(major: 8, minor: 1, patch: 27))
        #expect(CPAVersion("8.1.27")?.description == "8.1.27")
        #expect(CPAVersion("v6.3.36") == CPAVersion(major: 6, minor: 3, patch: 36))
        #expect(CPAVersion("latest") == nil)
    }
}
