import Foundation
import Testing

@testable import CPAQuotasKit

// Os casos partilhados com o CLI de gestão: as três regras que estão escritas em
// Python e em Swift. O ficheiro vive na pasta de testes do plugin e é lido também
// por `test_shared_cases.py`: mudar uma regra de um lado sem mudar a do outro
// falha um dos dois testes.

/// O ficheiro dos casos, por caminho relativo a este: quatro pastas acima fica a
/// raiz do repositório.
private let sharedCasesFile = URL(filePath: #filePath)
    .deletingLastPathComponent()
    .deletingLastPathComponent()
    .deletingLastPathComponent()
    .deletingLastPathComponent()
    .deletingLastPathComponent()
    .appending(path: "plugins/cpa-management/test/shared-cases.json")

/// O que o ficheiro traz. As notas (`about`, `leftOut`) são para quem o lê.
private struct SharedCases: Decodable {
    let readingState: [StateCase]
    let windowHeaders: [HeadersCase]
    let windowHeadersInAPool: [PoolHeadersCase]
    let levels: [LevelCase]

    static func load() throws -> SharedCases {
        try JSONDecoder().decode(SharedCases.self, from: Data(contentsOf: sharedCasesFile))
    }
}

/// Uma medição tal como o ficheiro a escreve.
private struct Measured: Decodable {
    let remainingPercent: Double
    let observedAt: String
    let resetAt: String
    let durationSeconds: Double

    /// A janela desta medição. O nome e o tipo não entram nas regras conferidas.
    var window: QuotaWindow {
        QuotaWindow(
            name: "7d",
            kind: .general,
            duration: durationSeconds,
            reset: instant(resetAt),
            reading: Reading(remainingPercent: remainingPercent, observedAt: instant(observedAt))
        )
    }
}

/// Um caso do estado de uma medição: uma janela a uma hora dada.
private struct StateCase: Decodable {
    let name: String
    let now: String
    let window: Measured
    let state: String
}

/// Um caso dos níveis: uma janela a uma hora dada.
private struct LevelCase: Decodable {
    let name: String
    let now: String
    let window: Measured
    /// `nil` quando a medição não marca a sua janela.
    let level: String?

    private enum CodingKeys: String, CodingKey {
        case name, now, window, level
    }

    init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        name = try fields.decode(String.self, forKey: .name)
        now = try fields.decode(String.self, forKey: .now)
        window = try fields.decode(Measured.self, forKey: .window)
        // Sem nível escreve-se `null`: uma chave em falta é um caso mal escrito.
        guard fields.contains(.level) else {
            throw DecodingError.keyNotFound(
                CodingKeys.level,
                .init(codingPath: fields.codingPath, debugDescription: "falta o nível do caso")
            )
        }
        level = try fields.decodeIfPresent(String.self, forKey: .level)
    }
}

/// Um caso da leitura das janelas: uma conta na forma da API de gestão, e as
/// janelas que saem dos seus cabeçalhos.
private struct HeadersCase: Decodable {
    struct Account: Decodable {
        let name: String
        let provider: String
        let email: String
        let quota: Group
        let modelQuotas: [String: Group]?

        private enum CodingKeys: String, CodingKey {
            case name, provider, email, quota
            case modelQuotas = "model_quotas"
        }
    }

    /// `quota`, e cada valor de `model_quotas`, com os nomes da API: volta a
    /// escrever-se em JSON tal como veio.
    struct Group: Codable {
        let observedAt: String?
        let signals: [String: String]

        private enum CodingKeys: String, CodingKey {
            case signals
            case observedAt = "observed_at"
        }
    }

    let name: String
    let account: Account
    let windows: [String: Measured]
}

/// Um caso da leitura das janelas num pool: as contas pela ordem em que a
/// resposta as traz, cada uma com as janelas que saem dos seus cabeçalhos.
private struct PoolHeadersCase: Decodable {
    struct One: Decodable {
        let account: HeadersCase.Account
        let windows: [String: Measured]
    }

    let name: String
    let accounts: [One]
}

/// O nome que o ficheiro dá a cada estado. De onde vem a medição antiga (a idade
/// ou o relógio) não entra: o CLI não o distingue.
private func name(of state: ReadingState) -> String {
    switch state {
    case .current: "current"
    case .old: "old"
    case .resetWithoutReading: "resetWithoutReading"
    }
}

/// O nome que o ficheiro dá a cada nível.
private func name(of level: QuotaLevel) -> String {
    switch level {
    case .normal: "normal"
    case .attention: "attention"
    case .critical: "critical"
    }
}

/// Um valor do ficheiro escrito em JSON, para o juntar a uma conta fictícia.
private func json(_ value: some Encodable) throws -> String {
    String(decoding: try JSONEncoder().encode(value), as: UTF8.self)
}

/// A conta de um caso, escrita em JSON na forma da API de gestão.
private func accountJSON(_ account: HeadersCase.Account) throws -> String {
    var replaced = ["quota": try json(account.quota)]
    if let modelQuotas = account.modelQuotas { replaced["model_quotas"] = try json(modelQuotas) }
    return accountJSON(name: account.name, provider: account.provider, email: account.email, replacing: replaced)
}

/// Confere as janelas que a app leu de uma conta com as que o ficheiro espera.
private func expectWindows(_ found: [QuotaWindow], are expected: [String: Measured], in label: String) {
    // Cada janela vem pelo nome que o provider lhe dá, em minúsculas.
    #expect(Set(found.map { $0.name.lowercased() }) == Set(expected.keys), "\(label)")
    #expect(found.count == expected.count, "\(label)")
    for window in found {
        guard let expected = expected[window.name.lowercased()] else { continue }
        let label: Comment = "\(label) · \(window.name)"
        // A quota restante compara-se arredondada a duas casas, como no ficheiro e no relatório do CLI.
        #expect(window.reading.remainingPercent.roundedToHundredths == expected.remainingPercent, label)
        #expect(window.reading.observedAt == instant(expected.observedAt), label)
        #expect(window.reset == instant(expected.resetAt), label)
        #expect(window.duration == expected.durationSeconds, label)
    }
}

@Suite("Os casos partilhados com o CLI de gestão")
struct SharedCasesTests {
    @Test("o ficheiro cobre as três regras")
    func coversTheThreeRules() throws {
        // Uma secção vazia era um teste a passar sem ver nada.
        let cases = try SharedCases.load()
        #expect(!cases.readingState.isEmpty)
        #expect(!cases.windowHeaders.isEmpty)
        #expect(!cases.windowHeadersInAPool.isEmpty)
        #expect(!cases.levels.isEmpty)
    }

    @Test("o estado de uma medição")
    func readingState() throws {
        for one in try SharedCases.load().readingState {
            let state = one.window.window.readingState(at: instant(one.now))
            #expect(name(of: state) == one.state, "\(one.name)")
        }
    }

    @Test("a leitura das janelas pelos cabeçalhos do provider")
    func windowHeaders() throws {
        for one in try SharedCases.load().windowHeaders {
            let listing = try listing(listingBody(try accountJSON(one.account)))
            #expect(listing.unreadableAccountCount == 0, "\(one.name)")
            let found = try #require(listing.accounts.first, "\(one.name)").windows
            expectWindows(found, are: one.windows, in: one.name)
        }
    }

    @Test("a leitura das janelas das contas de um pool, umas a seguir às outras")
    func windowHeadersInAPool() throws {
        for one in try SharedCases.load().windowHeadersInAPool {
            let accounts = try one.accounts.map { try accountJSON($0.account) }.joined(separator: ", ")
            let listing = try listing(Data("{\"files\": [\(accounts)]}".utf8))
            // Um cabeçalho que não se lê perde só a sua janela: nenhuma conta fica ilegível.
            #expect(listing.unreadableAccountCount == 0, "\(one.name)")
            #expect(listing.accounts.count == one.accounts.count, "\(one.name)")
            for expected in one.accounts {
                let label = "\(one.name) · \(expected.account.name)"
                let account = try #require(
                    listing.accounts.first { $0.credentialName == CredentialName(expected.account.name) },
                    "\(label)"
                )
                expectWindows(account.windows, are: expected.windows, in: label)
            }
        }
    }

    @Test("os níveis de 20% e 5%")
    func levels() throws {
        for one in try SharedCases.load().levels {
            let level = one.window.window.level(at: instant(one.now))
            #expect(level.map(name(of:)) == one.level, "\(one.name)")
        }
    }
}
