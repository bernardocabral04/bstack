import CPAQuotasKit
import Foundation

/// O modo dos dados fictícios (`--fixture <ficheiro>`): a app real, com o
/// transporte HTTP trocado por um ficheiro que traz, por pool, a resposta que a
/// API de gestão daria. O ficheiro é lido a cada consulta, o Keychain verdadeiro
/// nunca é lido e a app não escreve nada em disco.
enum FixtureMode {
    /// A loja de estado sobre o ficheiro de dados fictícios.
    @MainActor
    static func makeStore(file path: String, clock: any StoreClock) -> StateStore {
        let transport = FixtureTransport(file: URL(fileURLWithPath: path), now: { clock.now })
        let reader = ManagementReader(transport: transport, keychain: FixtureKeychain(file: URL(fileURLWithPath: path)))
        return StateStore(reader: reader, clock: clock)
    }
}
