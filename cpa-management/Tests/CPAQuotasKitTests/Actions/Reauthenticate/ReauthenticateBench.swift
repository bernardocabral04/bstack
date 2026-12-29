import Foundation
import Synchronization
import Testing

@testable import CPAQuotasKit

// A bancada dos testes de reautenticar: o falso da API de gestão no lugar do
// transporte, a escuta em localhost e o browser falsos, o relógio e o registo
// de alterações falsos, e o condutor com o lugar de reautenticar. Nenhum teste
// abre o browser, escuta numa porta verdadeira ou chama um pool.

/// Um browser falso: guarda os endereços que a app lhe pediu para abrir.
final class FakeBrowser: BrowserOpener {
    private let opened = Mutex<[URL]>([])
    private let fails = Mutex(false)

    var openedURLs: [URL] { opened.withLock { $0 } }

    /// O browser deixa de conseguir abrir.
    func failToOpen() {
        fails.withLock { $0 = true }
    }

    func open(_ url: URL) -> Bool {
        if fails.withLock({ $0 }) { return false }
        opened.withLock { $0.append(url) }
        return true
    }
}

/// Um transporte que passa os pedidos ao falso da API de gestão e deixa o teste
/// trocar a resposta a uma rota: é assim que um pool responde de uma forma que o
/// falso não sabe dar.
final class RewritingTransport: ManagementTransport {
    typealias Rewrite = @Sendable (ManagementRequest, ManagementResponse) -> ManagementResponse

    private let api: ManagementAPIFake
    private let rewrite: Rewrite

    init(_ api: ManagementAPIFake, rewrite: @escaping Rewrite) {
        self.api = api
        self.rewrite = rewrite
    }

    func send(_ request: ManagementRequest) async throws(TransportFailure) -> ManagementResponse {
        rewrite(request, try await api.send(request))
    }
}

/// Troca a resposta de `oauth/auth-url` pelo JSON que o teste dá, com o `state`
/// que o falso abriu.
func rewritingSignInAddress(_ fields: @escaping @Sendable (_ state: String) -> String) -> RewritingTransport.Rewrite {
    { request, response in
        guard request.path == "/v8/management/oauth/auth-url",
            let answer = try? JSONSerialization.jsonObject(with: response.body) as? [String: Any],
            let state = answer["state"] as? String
        else { return response }
        return ManagementResponse(status: 200, headers: response.headers, body: Data(fields(state).utf8))
    }
}

@MainActor
struct ReauthenticateBench {
    let api: ManagementAPIFake
    let clock: FakeClock
    let store: StateStore
    let log: FakeChangeLog
    let listener: FakeLoopbackListener
    let browser: FakeBrowser
    let driver: ActionDriver
    private let initial: [Pool: [FakeCredential]]

    /// Três pools fictícios. No Work, a conta Codex r…@example.org tem o token
    /// expirado e a Claude w…@example.com também; a d…@example.org está ativa.
    static let pools: [Pool: [FakeCredential]] = [
        .personal: [FakeCredential("ana@example.com")],
        .work: [
            FakeCredential("rita@example.org", provider: "codex", priority: 3, tokenExpired: true),
            FakeCredential("walter@example.com", priority: 2, tokenExpired: true),
            FakeCredential("dora@example.org", priority: 1),
        ],
        .studio: [FakeCredential("kim@example.org")],
    ]

    init(
        _ pools: [Pool: [FakeCredential]] = ReauthenticateBench.pools, listener: FakeLoopbackListener? = nil,
        rewrite: RewritingTransport.Rewrite? = nil
    ) {
        let api = ManagementAPIFake(pools)
        self.api = api
        initial = pools
        clock = FakeClock()
        let transport: any ManagementTransport = rewrite.map { RewritingTransport(api, rewrite: $0) } ?? api
        let reader = ManagementReader(transport: transport, keychain: FakeKeychain())
        store = StateStore(reader: reader, clock: clock)
        log = FakeChangeLog()
        self.listener = listener ?? FakeLoopbackListener()
        browser = FakeBrowser()
        driver = ActionDriver(
            store: store,
            seams: ActionSeams(reader: reader, clock: clock, changeLog: log, listener: self.listener),
            slots: ActionSlots(reauthenticate: ReauthenticateSlot(browser: browser)))
    }

    /// A conta com o endereço dado, como a primeira leitura a daria.
    func account(_ email: String = "rita@example.org", in pool: Pool = .work) async throws -> Account {
        let attempt = await ManagementReader(transport: ManagementAPIFake(initial), keychain: FakeKeychain())
            .read(pool, at: clock.now)
        return try #require(attempt.listing?.accounts.first { $0.credentialName.value.hasSuffix(email) })
    }

    /// O gesto: «Reauthenticate…» no menu da conta.
    @discardableResult
    func start(_ email: String = "rita@example.org", in pool: Pool = .work) async throws -> Bool {
        driver.start(.reauthenticate, on: try await account(email, in: pool))
    }

    /// Como o serviço faz quando a conta esperada entra: o token fica renovado.
    /// O falso não o faz sozinho, e por isso o teste di-lo.
    func renewTokenOnSignIn(_ email: String = "rita@example.org", in pool: Pool = .work) {
        api.before({ $0.path == "/v8/management/oauth/callback" }) { api in
            api.change(email, in: pool) { $0.tokenExpired = false }
        }
    }

    /// O ecrã que o lugar mostra, enquanto o mostra.
    var model: ReauthenticateModel? {
        if case .slot(.reauthenticate, let model) = driver.phase { model as? ReauthenticateModel } else { nil }
    }

    var result: ActionResult? {
        if case .result(let result) = driver.phase { result } else { nil }
    }

    /// Espera até o browser abrir.
    func browserOpened(sourceLocation: SourceLocation = #_sourceLocation) async {
        await eventually("o browser abre", sourceLocation: sourceLocation) { !browser.openedURLs.isEmpty }
    }

    /// Espera até a ação mostrar o resultado.
    func end(sourceLocation: SourceLocation = #_sourceLocation) async {
        await eventually("a ação acaba", sourceLocation: sourceLocation) {
            switch driver.phase {
            case .result, .stopped, nil: true
            default: false
            }
        }
    }

    /// O `state` da sessão que o pool abriu, tirado do endereço que o browser recebeu.
    var sessionState: String? {
        browser.openedURLs.last.flatMap { URLComponents(url: $0, resolvingAgainstBaseURL: false) }?
            .queryItems?.first { $0.name == "state" }?.value
    }

    /// O endereço com que o provider devolve o browser à porta de retorno.
    func returnURL(state: String?, port: Int = 1455) -> URL {
        URL(string: "http://localhost:\(port)/auth/callback?code=fake-code&state=\(state ?? "")")!
    }

    /// Adianta o relógio um segundo de cada vez, deixando a espera acordar a cada um.
    func advance(seconds: Int) async {
        for _ in 0..<seconds {
            await eventually("a espera do início de sessão dorme") { clock.sleeperCount > 0 }
            clock.advance(by: 1)
            await settle()
        }
    }

    /// Os pedidos do início de sessão que o pool recebeu, por caminho.
    var signInPaths: [String] {
        api.actionRequests.map { "\($0.method.rawValue) \($0.path)" }
    }
}
