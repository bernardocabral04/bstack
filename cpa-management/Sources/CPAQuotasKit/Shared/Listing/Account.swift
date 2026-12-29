import Foundation

/// Uma conta num pool: o par pool e `name` da credencial.
public struct Account: Hashable, Sendable {
    public let pool: Pool
    public let provider: Provider
    /// O `id` que o pool dá à conta. A reautenticação compara-o com o alvo que o
    /// pool confirma. Pode trazer o endereço completo, por isso só existe em memória.
    public let id: CredentialID
    /// O `name` da credencial: o alvo das ações com efeito. Contém o endereço
    /// completo, por isso só existe em memória.
    public let credentialName: CredentialName
    /// O que identifica a conta neste pool fora da memória da app.
    public let identityHash: AccountHash
    /// O endereço mascarado: a única forma em que o endereço sai do leitor.
    public let maskedAddress: String
    public let state: AccountState
    /// A prioridade da conta no pool. Uma conta sem prioridade vale 0.
    public let priority: Int
    /// As pausas por modelo em curso à hora da leitura.
    public let modelPauses: [ModelPause]
    /// As janelas com medição, uma por nome, ordenadas pelo nome. A ordem em que
    /// se mostram é das regras.
    public let windows: [QuotaWindow]

    public init(
        pool: Pool,
        provider: Provider,
        id: CredentialID,
        credentialName: CredentialName,
        identityHash: AccountHash,
        maskedAddress: String,
        state: AccountState,
        priority: Int,
        modelPauses: [ModelPause],
        windows: [QuotaWindow]
    ) {
        self.pool = pool
        self.provider = provider
        self.id = id
        self.credentialName = credentialName
        self.identityHash = identityHash
        self.maskedAddress = maskedAddress
        self.state = state
        self.priority = priority
        self.modelPauses = modelPauses
        self.windows = windows
    }

    /// A mesma conta, com estas janelas no lugar das suas.
    public func withWindows(_ windows: [QuotaWindow]) -> Account {
        Account(
            pool: pool, provider: provider, id: id, credentialName: credentialName, identityHash: identityHash,
            maskedAddress: maskedAddress, state: state, priority: priority, modelPauses: modelPauses,
            windows: windows)
    }
}

// O que a conta escreve de si num texto ou num registo é só o provider, o pool
// e o início do hash: o registo da app não leva endereços, nem mascarados.
extension Account: CustomStringConvertible, CustomDebugStringConvertible, CustomReflectable {
    public var description: String { "\(provider.name) account \(identityHash.hex.prefix(8)) in \(pool.name)" }
    public var debugDescription: String { description }
    public var customMirror: Mirror { Mirror(self, children: [:], displayStyle: .struct) }
}

/// O estado de uma conta. Uma conta tem um só estado de cada vez; só a ativa
/// pode servir.
public enum AccountState: CaseIterable, Hashable, Sendable {
    case disabled
    case needsReauthentication
    case tokenExpired
    case unavailable
    case error
    case active
    /// Qualquer valor de estado que a app não conhece.
    case unknown
}

/// Uma pausa por modelo: a conta está suspensa para um só modelo até uma hora certa.
public struct ModelPause: Hashable, Sendable {
    public let model: String
    public let until: Date
    /// O código HTTP que o provider deu, quando o pool o diz.
    public let httpStatus: Int?

    public init(model: String, until: Date, httpStatus: Int?) {
        self.model = model
        self.until = until
        self.httpStatus = httpStatus
    }
}

/// O `name` de uma credencial. Contém o endereço completo: fica em memória, só
/// para as ações com efeito, e nunca vai para o registo da app nem para disco.
/// Por isso não se codifica, e o que escreve de si num texto não é o valor.
public struct CredentialName: Hashable, Sendable {
    /// O valor a enviar ao pool numa ação com efeito. Não o escrever em lado nenhum.
    public let value: String

    public init(_ value: String) {
        self.value = value
    }
}

extension CredentialName: CustomStringConvertible, CustomDebugStringConvertible, CustomReflectable {
    public var description: String { "<credential name>" }
    public var debugDescription: String { description }
    public var customMirror: Mirror { Mirror(self, children: [:], displayStyle: .struct) }
}

/// O `id` que um pool dá a uma conta. Pode trazer o endereço completo, e
/// trata-se como o `name` da credencial: fica em memória, só para as ações com
/// efeito, não se codifica, e o que escreve de si num texto não é o valor.
public struct CredentialID: Hashable, Sendable {
    /// O valor a comparar com o alvo que o pool confirma. Não o escrever em lado nenhum.
    public let value: String

    public init(_ value: String) {
        self.value = value
    }
}

extension CredentialID: CustomStringConvertible, CustomDebugStringConvertible, CustomReflectable {
    public var description: String { "<credential id>" }
    public var debugDescription: String { description }
    public var customMirror: Mirror { Mirror(self, children: [:], displayStyle: .struct) }
}

/// O que identifica uma conta num pool fora da memória da app: o SHA-256 de
/// pool, provider e `name` da credencial, em hexadecimal. É o que a memória dos
/// avisos e o registo de alterações guardam.
public struct AccountHash: Hashable, Sendable, CustomStringConvertible {
    public let hex: String

    public init(hex: String) {
        self.hex = hex
    }

    public var description: String { hex }
}
