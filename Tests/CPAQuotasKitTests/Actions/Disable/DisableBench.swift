import Foundation
import Testing

@testable import CPAQuotasKit

// A bancada de desativar e reativar: o falso da API de gestão no lugar do
// transporte, a loja sobre o mesmo leitor, o registo falso e o condutor com o
// lugar desta ação. Nenhum teste toca na rede, no Keychain nem na pasta da app.

@MainActor
struct DisableBench {
    let api: ManagementAPIFake
    let clock: FakeClock
    let store: StateStore
    let log: FakeChangeLog
    let driver: ActionDriver
    private let initial: [Pool: [FakeCredential]]
    private let unknownState: Set<String>

    /// Uma conta fictícia com a quota restante dada na janela geral de 7 dias.
    static func credential(
        _ email: String, provider: String = "claude", left: Double? = nil, disabled: Bool = false,
        tokenExpired: Bool = false, priority: Int? = 1
    ) -> FakeCredential {
        var credential = FakeCredential(
            email, provider: provider, disabled: disabled, priority: priority, tokenExpired: tokenExpired)
        credential.usedPercent = left.map { 100 - $0 }
        return credential
    }

    /// Três pools fictícios. No Work, a conta do gesto tem uma companheira ativa
    /// com 41%; a do Studio está desativada.
    static let pools: [Pool: [FakeCredential]] = [
        .personal: [credential("ana@example.com", left: 70)],
        .work: [
            credential("walter@example.com", left: 80, priority: 2),
            credential("dora@example.org", left: 41),
        ],
        .studio: [credential("kim@example.org", disabled: true)],
    ]

    /// - Parameter unknownState: os endereços das contas a que o pool dá um
    ///   `status` que a app não conhece.
    init(_ pools: [Pool: [FakeCredential]] = DisableBench.pools, unknownState: Set<String> = []) {
        api = ManagementAPIFake(pools)
        initial = pools
        self.unknownState = unknownState
        clock = FakeClock()
        let transport = UnknownStateTransport(api: api, emails: unknownState)
        let reader = ManagementReader(transport: transport, keychain: FakeKeychain())
        store = StateStore(reader: reader, clock: clock)
        log = FakeChangeLog()
        driver = ActionDriver(
            store: store,
            seams: ActionSeams(reader: reader, clock: clock, changeLog: log, listener: nil),
            // Só o lugar desta ação: os das outras não entram no que o banco oferece.
            slots: ActionSlots([DisableSlot()]))
    }

    /// A conta com o endereço dado, como a primeira leitura a daria: é sobre
    /// uma conta assim que o gesto nasce.
    func account(_ email: String, in pool: Pool) async throws -> Account {
        let attempt = await ManagementReader(
            transport: UnknownStateTransport(api: ManagementAPIFake(initial), emails: unknownState),
            keychain: FakeKeychain())
            .read(pool, at: clock.now)
        return try #require(attempt.listing?.accounts.first { $0.credentialName.value.hasSuffix(email) })
    }

    /// O gesto, e a espera pela confirmação que a janela mostra.
    func confirmation(
        _ command: AccountCommand, on email: String, in pool: Pool, sourceLocation: SourceLocation = #_sourceLocation
    ) async throws -> DisableConfirmationModel {
        #expect(driver.start(command, on: try await account(email, in: pool)), sourceLocation: sourceLocation)
        return try await nextConfirmation(sourceLocation: sourceLocation)
    }

    /// Espera pela confirmação que a janela mostra agora.
    func nextConfirmation(
        after previous: DisableConfirmationModel? = nil, sourceLocation: SourceLocation = #_sourceLocation
    ) async throws -> DisableConfirmationModel {
        var shown: DisableConfirmationModel?
        await eventually("a confirmação aparece", sourceLocation: sourceLocation) {
            guard case .slot(_, let model) = driver.phase, let model = model as? DisableConfirmationModel,
                model !== previous
            else { return false }
            shown = model
            return true
        }
        return try #require(shown, sourceLocation: sourceLocation)
    }

    /// Espera até a janela mostrar o resultado.
    func result(sourceLocation: SourceLocation = #_sourceLocation) async throws -> ActionResult {
        var shown: ActionResult?
        await eventually("o resultado aparece", sourceLocation: sourceLocation) {
            guard case .result(let result) = driver.phase else { return false }
            shown = result
            return true
        }
        return try #require(shown, sourceLocation: sourceLocation)
    }

    /// As escritas que o pool recebeu: tudo o que não é a listagem.
    var writes: [ManagementRequest] { api.actionRequests }
}

/// O transporte do falso da API de gestão, com um `status` que a app não conhece
/// nas contas dadas. O resto passa tal como o falso o responde.
struct UnknownStateTransport: ManagementTransport {
    let api: ManagementAPIFake
    let emails: Set<String>

    func send(_ request: ManagementRequest) async throws(TransportFailure) -> ManagementResponse {
        let response = try await api.send(request)
        guard !emails.isEmpty, request.isListing,
            var body = (try? JSONSerialization.jsonObject(with: response.body)) as? [String: Any],
            let files = body["files"] as? [[String: Any]]
        else { return response }
        body["files"] = files.map { file in
            var file = file
            if let email = file["email"] as? String, emails.contains(email) { file["status"] = "mystery" }
            return file
        }
        guard let data = try? JSONSerialization.data(withJSONObject: body) else { return response }
        return ManagementResponse(status: response.status, headers: response.headers, body: data)
    }
}
