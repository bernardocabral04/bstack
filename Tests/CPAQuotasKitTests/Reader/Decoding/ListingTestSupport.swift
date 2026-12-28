import Foundation
import Testing

@testable import CPAQuotasKit

// O que os testes da descodificação partilham: a hora dada, as respostas
// fictícias e a forma curta de descodificar uma.

/// A hora dada aos testes: 16 de dezembro de 2026, 12:00 UTC.
let listingNow = Date(timeIntervalSince1970: 1_797_422_400)

/// Uma hora escrita como a API a escreve, para os valores esperados.
func instant(_ text: String) -> Date {
    try! Date(text, strategy: .iso8601)
}

/// O corpo de uma resposta fictícia guardada em `Fixtures/listing/`.
func listingFixture(_ name: String) throws -> Data {
    let url = try #require(
        Bundle.module.url(forResource: name, withExtension: "json", subdirectory: "Fixtures/listing"),
        "Falta a fixture \(name).json"
    )
    return try Data(contentsOf: url)
}

/// Descodifica uma resposta com o cabeçalho da versão dado.
func decode(
    _ body: Data,
    version: String? = "8.1.27",
    pool: Pool = .work,
    now: Date = listingNow
) -> ListingAnswer {
    var headers: [String: String] = ["Content-Type": "application/json"]
    if let version { headers["X-CPA-VERSION"] = version }
    return ListingDecoder.decode(body: body, headers: headers, pool: pool, now: now)
}

/// A listagem de uma resposta que a app conhece; falha o teste se não for.
func listing(
    _ body: Data,
    version: String? = "8.1.27",
    pool: Pool = .work,
    now: Date = listingNow
) throws -> PoolListing {
    guard case .listing(let listing) = decode(body, version: version, pool: pool, now: now) else {
        throw ListingTestFailure.unknownAnswer
    }
    return listing
}

enum ListingTestFailure: Error {
    case unknownAnswer
}

/// Uma conta Claude fictícia com todos os campos do contrato, escrita em JSON.
/// Cada teste troca, junta ou retira campos a partir daqui.
///
/// O `name` de uma credencial verdadeira é o nome de um ficheiro e acaba em
/// `.json`. Aqui acaba no endereço: a guarda contra dados reais lê o que vem
/// colado a um endereço como parte do seu domínio.
func accountJSON(
    name: String = "claude-ana@example.com",
    provider: String = "claude",
    email: String = "ana@example.com",
    replacing replaced: [String: String] = [:],
    removing removed: Set<String> = []
) -> String {
    var fields: [String: String] = [
        "id": "\"\(name)\"",
        "name": "\"\(name)\"",
        "provider": "\"\(provider)\"",
        "email": "\"\(email)\"",
        "status": "\"active\"",
        "disabled": "false",
        "unavailable": "false",
        "requires_sign_in": "false",
        "renewal_state": "\"renewal_verified\"",
        "access_token_expires_at": "\"2026-12-16T19:30:00Z\"",
        "priority": "1",
        "cooldowns": "[]",
        "quota": "{\"signals\": {}}",
    ]
    for (field, value) in replaced { fields[field] = value }
    for field in removed { fields[field] = nil }
    let body = fields.keys.sorted().map { "\"\($0)\": \(fields[$0]!)" }.joined(separator: ", ")
    return "{\(body)}"
}

/// O corpo de uma resposta com as contas dadas.
func listingBody(_ accounts: String...) -> Data {
    Data("{\"files\": [\(accounts.joined(separator: ", "))]}".utf8)
}
