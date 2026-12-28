import Foundation

/// Como um pool foi lido numa consulta em que pelo menos um pool foi lido.
public enum PoolRead: Hashable, Sendable {
    /// Lido: vieram todas as contas.
    case read(PoolListing)
    /// Respondeu em parte: há uma conta ilegível ou de estado desconhecido. O que
    /// veio continua válido.
    case partial(PoolListing)
    /// O pool que deixou de responder: o serviço não respondeu a uma consulta em
    /// que outro pool foi lido. Só existe dentro de uma consulta assim.
    case unreachable(NoAnswer)
    /// A app não o consegue ler por uma razão do seu lado. O serviço pode estar bem.
    case noAccess(NoAccessReason)

    /// A leitura de um pool, numa consulta em que outro pool foi lido.
    public init(_ attempt: PoolReadAttempt) {
        switch attempt {
        case .read(let listing): self = .read(listing)
        case .partial(let listing): self = .partial(listing)
        case .failed(let noAnswer): self = .unreachable(noAnswer)
        case .noAccess(let reason): self = .noAccess(reason)
        }
    }

    /// O que veio do pool, quando foi lido, no todo ou em parte.
    public var listing: PoolListing? {
        switch self {
        case .read(let listing), .partial(let listing): listing
        case .unreachable, .noAccess: nil
        }
    }

    /// A forma como o pool foi lido, sem o que veio dele.
    public var status: PoolReadStatus {
        switch self {
        case .read: .read
        case .partial: .partial
        case .unreachable: .unreachable
        case .noAccess(let reason): .noAccess(reason)
        }
    }
}

/// A forma como um pool foi lido, sem o que veio dele.
public enum PoolReadStatus: Hashable, Sendable {
    case read
    case partial
    case unreachable
    case noAccess(NoAccessReason)
}

/// A leitura de um pool sozinho: o que cada pedido deu, antes de se saber se
/// outro pool foi lido. É também a leitura só do pool alvo de uma ação com efeito.
public enum PoolReadAttempt: Hashable, Sendable {
    /// Lido: vieram todas as contas.
    case read(PoolListing)
    /// Respondeu em parte. O que veio continua válido.
    case partial(PoolListing)
    /// A leitura falhou: o serviço não respondeu. Não é um pool que deixou de
    /// responder: isso só se diz numa consulta em que outro pool foi lido.
    case failed(NoAnswer)
    /// A app não o consegue ler por uma razão do seu lado.
    case noAccess(NoAccessReason)

    /// O que veio do pool, quando foi lido, no todo ou em parte.
    public var listing: PoolListing? {
        switch self {
        case .read(let listing), .partial(let listing): listing
        case .failed, .noAccess: nil
        }
    }
}

/// Como é que um pool ficou sem responder a uma leitura.
public enum NoAnswer: Hashable, Sendable {
    /// Sem resposta dentro do corte.
    case timedOut
    /// Ligação recusada, ou sem rede até ao pool.
    case noConnection
    /// O serviço respondeu com um erro seu.
    case serverError
}

/// Porque é que um pool está sem acesso.
public enum NoAccessReason: Hashable, Sendable {
    /// Falta a chave de gestão desse pool.
    case noKey
    /// O pool rejeitou a chave guardada.
    case keyRejected
    /// O pool bloqueou o Mac por falhas de autenticação, até à hora dada.
    case blocked(until: Date)
    /// A API de gestão do pool está desligada.
    case managementAPIOff
    /// O pool corre uma versão abaixo de `CPAVersion.minimumReadable`.
    case oldVersion
    /// A resposta não é a que a app conhece.
    case unexpectedResponse
}

extension CPAVersion {
    /// A versão mínima do CLIProxyAPI que a app lê: a primeira com os campos de
    /// renovação do token.
    public static let minimumReadable = CPAVersion(major: 8, minor: 0, patch: 48)
}

extension PoolListing {
    /// O pool de versão desconhecida: foi lido e não disse a versão do CLIProxyAPI,
    /// ou disse-a numa forma que a app não sabe ler. Lê-se pela forma, como os outros.
    public var unknownVersion: Bool { version == nil }
}
