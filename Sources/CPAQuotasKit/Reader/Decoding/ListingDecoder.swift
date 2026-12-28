import Foundation

/// Descodifica a resposta de um pool a `GET /v8/management/credentials`.
///
/// Lê só o contrato: o cabeçalho `X-CPA-VERSION`, `files` e, por conta, os campos
/// de `ContractAccount`. O resto da resposta não é lido. A leitura é pela forma,
/// sem marca de versão, e é tolerante: uma conta que não se consegue ler não
/// deita abaixo as outras.
enum ListingDecoder {
    /// O cabeçalho em que o pool diz a versão do CLIProxyAPI.
    static let versionHeader = "X-CPA-VERSION"

    /// - Parameters:
    ///   - body: o corpo da resposta.
    ///   - headers: os cabeçalhos da resposta; os nomes comparam-se sem distinguir maiúsculas.
    ///   - pool: o pool que respondeu.
    ///   - now: a hora da leitura. Decide se um token já expirou e se uma pausa
    ///     por modelo ainda está em curso.
    static func decode(body: Data, headers: [String: String], pool: Pool, now: Date) -> ListingAnswer {
        guard let contract = try? JSONDecoder().decode(ContractListing.self, from: body) else {
            return .unknownAnswer
        }

        var readable: [(provider: Provider, account: ContractAccount)] = []
        var unreadableAccountCount = 0
        for entry in contract.files {
            switch entry {
            case .account(let provider, let account): readable.append((provider, account))
            case .unreadable: unreadableAccountCount += 1
            case .otherProvider: break
            }
        }

        // A máscara decide-se entre as contas do mesmo provider.
        var maskedAddresses = [String](repeating: "", count: readable.count)
        for provider in Provider.allCases {
            let positions = readable.indices.filter { readable[$0].provider == provider }
            let masks = AddressMask.masks(for: positions.map { readable[$0].account.address })
            for (position, mask) in zip(positions, masks) { maskedAddresses[position] = mask }
        }

        let accounts = readable.indices.map { position in
            let (provider, account) = readable[position]
            return Account(
                pool: pool,
                provider: provider,
                id: CredentialID(account.id),
                credentialName: CredentialName(account.name),
                identityHash: AccountIdentity.hash(pool: pool, provider: provider, credentialName: account.name),
                maskedAddress: maskedAddresses[position],
                state: account.state(at: now),
                priority: account.priority ?? 0,
                modelPauses: account.modelPauses(at: now),
                windows: WindowHeaders.windows(
                    of: provider,
                    in: [account.quota] + (account.modelQuotas ?? [:]).sorted { $0.key < $1.key }.map(\.value)
                )
            )
        }

        return .listing(
            PoolListing(
                pool: pool,
                version: version(in: headers),
                accounts: accounts,
                unreadableAccountCount: unreadableAccountCount
            )
        )
    }

    /// A versão que o pool disse. Em falta, ou numa forma que a app não sabe ler,
    /// é o mesmo caso: versão desconhecida.
    private static func version(in headers: [String: String]) -> CPAVersion? {
        let name = versionHeader.lowercased()
        guard let value = headers.first(where: { $0.key.lowercased() == name })?.value else { return nil }
        return CPAVersion(value)
    }
}

// MARK: - O contrato

/// O corpo da resposta: do topo só se lê `files`.
private struct ContractListing: Decodable {
    let files: [ContractEntry]
}

/// Uma entrada de `files`. Descodificá-la nunca falha: o que não se consegue ler
/// fica dito aqui, para as outras entradas se lerem.
private enum ContractEntry: Decodable {
    case account(Provider, ContractAccount)
    /// Falta um campo do contrato, ou vem com outro tipo.
    case unreadable
    /// Uma conta de um provider que a app não mostra.
    case otherProvider

    private struct ProviderField: Decodable {
        let provider: String
    }

    init(from decoder: Decoder) {
        // O provider lê-se primeiro: uma conta de outro provider ignora-se sem se
        // olhar para o resto.
        guard let name = (try? ProviderField(from: decoder))?.provider else {
            self = .unreadable
            return
        }
        guard let provider = Provider(listingName: name) else {
            self = .otherProvider
            return
        }
        guard let account = try? ContractAccount(from: decoder) else {
            self = .unreadable
            return
        }
        self = .account(provider, account)
    }
}

extension Provider {
    /// O provider pelo nome que a listagem lhe dá.
    fileprivate init?(listingName: String) {
        switch listingName.lowercased() {
        case "claude": self = .claude
        case "codex": self = .codex
        default: return nil
        }
    }
}

/// Os campos de uma conta que a app lê. Um campo obrigatório em falta ou de outro
/// tipo falha a descodificação, e a conta fica ilegível.
private struct ContractAccount: Decodable {
    let id: String
    let name: String
    let address: Address
    let status: String
    let disabled: Bool
    let unavailable: Bool
    let requiresSignIn: Bool
    let renewalState: String
    /// Ausente quando o pool não conhece a expiração do token.
    let accessTokenExpiresAt: Timestamp?
    /// Ausente quando o ficheiro da conta não tem prioridade.
    let priority: Int?
    let cooldowns: [ContractCooldown]
    let quota: ContractQuota
    /// Ausente quando nenhum modelo tem medição.
    let modelQuotas: [String: ContractQuota]?

    private enum CodingKeys: String, CodingKey {
        case id, name, status, disabled, unavailable, priority, cooldowns, quota
        case address = "email"
        case requiresSignIn = "requires_sign_in"
        case renewalState = "renewal_state"
        case accessTokenExpiresAt = "access_token_expires_at"
        case modelQuotas = "model_quotas"
    }

    init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        id = try fields.decode(String.self, forKey: .id)
        name = try fields.decode(String.self, forKey: .name)
        // O alvo de uma ação é o `name`: sem ele a conta não se identifica.
        guard !name.isEmpty else {
            throw DecodingError.dataCorruptedError(forKey: .name, in: fields, debugDescription: "name vazio")
        }
        address = try fields.decode(Address.self, forKey: .address)
        status = try fields.decode(String.self, forKey: .status)
        disabled = try fields.decode(Bool.self, forKey: .disabled)
        unavailable = try fields.decode(Bool.self, forKey: .unavailable)
        requiresSignIn = try fields.decode(Bool.self, forKey: .requiresSignIn)
        renewalState = try fields.decode(String.self, forKey: .renewalState)
        accessTokenExpiresAt = try fields.decodeIfPresent(Timestamp.self, forKey: .accessTokenExpiresAt)
        priority = try fields.decodeIfPresent(Int.self, forKey: .priority)
        cooldowns = try fields.decode([ContractCooldown].self, forKey: .cooldowns)
        quota = try fields.decode(ContractQuota.self, forKey: .quota)
        modelQuotas = try fields.decodeIfPresent([String: ContractQuota].self, forKey: .modelQuotas)
    }

    /// Os valores de `renewal_state` que pedem um novo início de sessão.
    private static let renewalStatesAskingForSignIn: Set<String> = ["sign_in_required", "expired_sign_in_required"]

    /// O estado da conta, pela ordem fixa: a primeira condição que valer decide.
    /// O texto de `status_message` não é lido.
    func state(at now: Date) -> AccountState {
        if disabled { return .disabled }
        if requiresSignIn || Self.renewalStatesAskingForSignIn.contains(renewalState) {
            return .needsReauthentication
        }
        if let expiry = accessTokenExpiresAt, expiry.date <= now { return .tokenExpired }
        if unavailable { return .unavailable }
        switch status {
        case "error": return .error
        case "active": return .active
        default: return .unknown
        }
    }

    /// As pausas por modelo: os `cooldowns` de um modelo com fim no futuro.
    func modelPauses(at now: Date) -> [ModelPause] {
        cooldowns.compactMap { cooldown in
            guard let model = cooldown.model, cooldown.retryAt.date > now else { return nil }
            return ModelPause(model: model, until: cooldown.retryAt.date, httpStatus: cooldown.httpStatus)
        }
    }
}

/// Um item de `cooldowns`.
private struct ContractCooldown: Decodable {
    /// O modelo em pausa. `nil` quando a pausa não é de um modelo (é da conta
    /// inteira, ou de um âmbito que a app não conhece).
    let model: String?
    let httpStatus: Int?
    let retryAt: Timestamp

    private enum CodingKeys: String, CodingKey {
        case scope
        case modelKey = "model_key"
        case httpStatus = "http_status"
        case retryAt = "retry_at"
    }

    init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        let scope = try fields.decode(String.self, forKey: .scope)
        // `model_key` só vem no âmbito de modelo, e aí é do contrato.
        model = scope == "model" ? try fields.decode(String.self, forKey: .modelKey) : nil
        httpStatus = try fields.decodeIfPresent(Int.self, forKey: .httpStatus)
        retryAt = try fields.decode(Timestamp.self, forKey: .retryAt)
    }
}

/// `quota`, e cada valor de `model_quotas`: os cabeçalhos da última resposta do
/// provider com dados de quota, e a hora em que chegou.
struct ContractQuota: Decodable {
    /// Ausente enquanto a conta não serviu um pedido desde que o pool arrancou.
    let observedAt: Date?
    let signals: [String: String]

    private enum CodingKeys: String, CodingKey {
        case signals
        case observedAt = "observed_at"
    }

    init(observedAt: Date?, signals: [String: String]) {
        self.observedAt = observedAt
        self.signals = signals
    }

    init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        observedAt = try fields.decodeIfPresent(Timestamp.self, forKey: .observedAt)?.date
        signals = try fields.decode([String: String].self, forKey: .signals)
    }
}

/// Uma hora tal como a API de gestão a escreve: RFC 3339, com ou sem frações de
/// segundo. Outra forma falha a descodificação.
private struct Timestamp: Decodable {
    let date: Date

    init(from decoder: Decoder) throws {
        let text = try decoder.singleValueContainer().decode(String.self)
        let whole = Date.ISO8601FormatStyle(includingFractionalSeconds: false)
        let fractional = Date.ISO8601FormatStyle(includingFractionalSeconds: true)
        guard let date = (try? whole.parse(text)) ?? (try? fractional.parse(text)) else {
            throw DecodingError.dataCorrupted(
                .init(codingPath: decoder.codingPath, debugDescription: "hora numa forma desconhecida")
            )
        }
        self.date = date
    }
}

/// Um endereço completo, com a sua parte local e o seu domínio. Só existe
/// dentro do leitor: para fora sai mascarado, e o que escreve de si num texto
/// não é o endereço.
struct Address: Decodable, Equatable, CustomStringConvertible, CustomDebugStringConvertible, CustomReflectable {
    var description: String { "<address>" }
    var debugDescription: String { description }
    var customMirror: Mirror { Mirror(self, children: [:], displayStyle: .struct) }

    let local: String
    let domain: String

    /// `nil` quando o texto não tem a forma de um endereço.
    init?(_ text: String) {
        guard let at = text.lastIndex(of: "@") else { return nil }
        let local = text[..<at]
        let domain = text[text.index(after: at)...]
        guard !local.isEmpty, !domain.isEmpty else { return nil }
        self.local = String(local)
        self.domain = domain.lowercased()
    }

    init(from decoder: Decoder) throws {
        let text = try decoder.singleValueContainer().decode(String.self)
        guard let address = Address(text) else {
            // A mensagem não leva o texto: pode ser um endereço.
            throw DecodingError.dataCorrupted(
                .init(codingPath: decoder.codingPath, debugDescription: "email sem a forma de um endereço")
            )
        }
        self = address
    }
}
