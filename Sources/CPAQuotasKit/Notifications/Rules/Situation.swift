import CryptoKit
import Foundation

/// Uma situação: uma condição do CPA de que a app avisa uma vez. É o que as
/// regras dos avisos mandam enviar; o texto e o som são de quem entrega.
public struct Situation: Hashable, Sendable {
    /// O que identifica a situação fora da memória da app. É também o
    /// identificador do aviso: enviar uma situação com o identificador de um
    /// aviso já entregue troca esse aviso pelo novo.
    public let id: SituationHash
    public let kind: Kind

    public enum Kind: Hashable, Sendable {
        /// Uma janela de uma conta cruzou um limiar de quota.
        /// - Parameter accounts: a conta em cada pool que o aviso nomeia, pela
        ///   ordem fixa dos pools. Mais de uma numa conta partilhada.
        case quotaThreshold(QuotaThreshold, window: QuotaWindow, accounts: [Account])
        /// Uma conta a reautenticar. O estado de cada conta diz se o token
        /// expirou ou se o pool pede nova autenticação.
        case reauthentication(accounts: [Account])
        /// Uma pausa por modelo, com a hora de fim que o aviso anuncia.
        case modelPause(ModelPause, accounts: [Account])
        /// Um pool que deixou de responder enquanto outro responde.
        case poolUnreachable(Pool)
    }

    public init(id: SituationHash, kind: Kind) {
        self.id = id
        self.kind = kind
    }
}

/// Um limiar de quota de que a app avisa.
public enum QuotaThreshold: CaseIterable, Hashable, Sendable {
    /// Os 20%.
    case attention
    /// Os 5%.
    case critical

    /// O limiar que o nível de uma janela cruzou; `nil` acima dos 20%.
    init?(_ level: QuotaLevel) {
        switch level {
        case .normal: return nil
        case .attention: self = .attention
        case .critical: self = .critical
        }
    }

    /// Quem foi avisado deste limiar já não é avisado do outro: o de 5% cobre
    /// os dois, o de 20% só o seu.
    func covers(_ other: QuotaThreshold) -> Bool {
        self == .critical || other == .attention
    }
}

/// O hash do que identifica uma situação: um SHA-256 em hexadecimal. É a única
/// coisa de uma situação que a memória dos avisos guarda.
public struct SituationHash: Hashable, Sendable, CustomStringConvertible {
    public let hex: String

    public init(hex: String) {
        self.hex = hex
    }

    public var description: String { hex }
}

// O que entra em cada hash. Os nomes são fixos: mudar um deles muda os hashes
// já guardados em disco.
//
// Cada hash tem duas partes: abre com o hash do pool da situação, e segue com
// o SHA-256 do resto do que a identifica. É assim que as regras sabem, sem a
// memória guardar mais nada, se uma situação que deixou de vir é de um pool que
// esta consulta leu por inteiro, e qual é a mesma situação da conta partilhada
// noutro pool: a que tem a mesma segunda parte.
//
// A conta entra pelo provider e pelo `name`, que com o pool são o que a
// identifica (RUL-11), e não pelo hash que ela traz: a mesma situação noutro
// pool tem de se reconhecer mesmo quando a conta já saiu dele.
extension SituationHash {
    /// O limiar de quota de uma janela de uma conta num pool. A situação de uma
    /// conta partilhada identifica-se pelo conjunto destes, um por pool. As
    /// regras calculam-no também para um pool onde a consulta não viu a conta,
    /// para retirar o aviso que for dele.
    static func quota(
        pool: Pool, provider: Provider, credentialName: CredentialName, window: QuotaWindow
    ) -> SituationHash {
        // A janela geral identifica-se pela duração: duas janelas gerais Codex
        // com a mesma duração são uma só, e o nome da que fica pode alternar.
        let windowName =
            if window.kind == .general, let duration = window.duration {
                "general/\(Int(duration))"
            } else {
                "named/\(window.name.lowercased())"
            }
        return SituationHash(pool: pool, parts: ["quota", name(of: provider), credentialName.value, windowName])
    }

    static func reauthentication(_ account: Account) -> SituationHash {
        SituationHash(
            pool: account.pool,
            parts: ["reauthentication", name(of: account.provider), account.credentialName.value])
    }

    static func modelPause(_ account: Account, model: String) -> SituationHash {
        SituationHash(
            pool: account.pool,
            parts: ["model-pause", name(of: account.provider), account.credentialName.value, model])
    }

    static func unreachable(_ pool: Pool) -> SituationHash {
        // O pool entra também na segunda parte: cada pool é uma situação só sua.
        SituationHash(pool: pool, parts: ["unreachable", pool.id])
    }

    /// As duas são a mesma situação da conta partilhada, em pools diferentes.
    func isSibling(of other: SituationHash) -> Bool {
        self != other && hex.dropFirst(Self.poolPrefixLength) == other.hex.dropFirst(Self.poolPrefixLength)
    }

    /// O pool da situação. `nil` for a pool that is no longer configured.
    var pool: Pool? {
        Pool.allCases.first(where: isOf)
    }

    /// A situação é deste pool.
    func isOf(_ pool: Pool) -> Bool {
        hex.hasPrefix(Self.poolPrefix(pool))
    }

    private init(pool: Pool, parts: [String]) {
        self.init(hex: Self.poolPrefix(pool) + Self.digest(parts))
    }

    /// Quantos algarismos hexadecimais do hash do pool abrem cada hash.
    private static let poolPrefixLength = 16

    private static func poolPrefix(_ pool: Pool) -> String {
        String(digest(["pool", pool.id]).prefix(poolPrefixLength))
    }

    private static func name(of provider: Provider) -> String {
        switch provider {
        case .claude: "claude"
        case .codex: "codex"
        }
    }

    private static func digest(_ parts: [String]) -> String {
        SHA256.hash(data: Data(parts.joined(separator: "\n").utf8)).map { String(format: "%02x", $0) }.joined()
    }
}
