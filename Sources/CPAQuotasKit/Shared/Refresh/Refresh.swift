import Foundation

/// Uma consulta: uma leitura do estado dos pools.
public enum Refresh: Hashable, Sendable {
    /// Pelo menos um pool foi lido, no todo ou em parte. Traz os pools.
    case succeeded(reads: [Pool: PoolRead])
    /// A consulta falhada: nenhum pool foi lido. Cada pool traz o que o seu
    /// pedido deu; nenhum é um pool que deixou de responder.
    case failed(RefreshFailure, attempts: [Pool: PoolReadAttempt])

    /// A consulta que as leituras dos pools dão.
    /// - Parameter failure: a razão a dar quando nenhum pool foi lido.
    public init(attempts: [Pool: PoolReadAttempt], failure: @autoclosure () -> RefreshFailure) {
        if attempts.values.contains(where: { $0.listing != nil }) {
            self = .succeeded(reads: attempts.mapValues(PoolRead.init))
        } else {
            self = .failed(failure(), attempts: attempts)
        }
    }

    /// Como cada pool foi lido. Vazio numa consulta falhada.
    public var reads: [Pool: PoolRead] {
        switch self {
        case .succeeded(let reads): reads
        case .failed: [:]
        }
    }

    /// A razão da consulta falhada; `nil` quando pelo menos um pool foi lido.
    public var failure: RefreshFailure? {
        switch self {
        case .succeeded: nil
        case .failed(let failure, _): failure
        }
    }

    /// A consulta incompleta: pelo menos um pool foi lido e outro não foi, ou só o
    /// foi em parte. O que veio de cada pool continua válido.
    public var incomplete: Bool {
        guard case .succeeded(let reads) = self else { return false }
        return Pool.allCases.contains { pool in
            if case .read = reads[pool] { false } else { true }
        }
    }
}

/// A consulta falhada: nenhum dos pools foi lido.
public enum RefreshFailure: Hashable, Sendable {
    case noConnection
    case timedOut
    case unexpectedFormat
    case noKeys
}

/// O resultado da última tentativa de consulta.
public enum RefreshAttempt: Hashable, Sendable {
    /// Pelo menos um pool foi lido.
    case succeeded(at: Date, incomplete: Bool)
    /// Nenhum pool foi lido. Ficam as últimas leituras, exceto num pool sem acesso:
    /// passa a esse estado, com a razão e sem contas, e a sua última leitura fica
    /// guardada para quando voltar a ser lido (ADR 0020).
    case failed(RefreshFailure, at: Date)
}

/// O que a loja de estado tem de um pool.
public struct PoolState: Hashable, Sendable {
    /// Como o pool foi lido da última vez que uma leitura o disse.
    public let status: PoolReadStatus
    /// A última leitura do pool, com a medição mais recente já vista de cada janela
    /// de cada conta. `nil` enquanto o pool não for lido desde o arranque, e num
    /// pool sem acesso, que não mostra contas.
    public let lastReading: PoolListing?
    /// A hora da última leitura.
    public let lastReadAt: Date?

    public init(status: PoolReadStatus, lastReading: PoolListing?, lastReadAt: Date?) {
        self.status = status
        self.lastReading = lastReading
        self.lastReadAt = lastReadAt
    }
}

/// O que a loja de estado sabe: só existe em memória.
public struct RefreshState: Hashable, Sendable {
    /// Os pools de que uma leitura já disse alguma coisa. Depois de arrancar, e
    /// até à primeira consulta, não há nenhum.
    public var pools: [Pool: PoolState]
    /// A hora da última atualização: a da última consulta bem-sucedida.
    public var lastRefreshAt: Date?
    /// O resultado da última tentativa.
    public var lastAttempt: RefreshAttempt?
    /// As contas partilhadas entre os pools que mostram contas: os lidos, no todo
    /// ou em parte, e os que deixaram de responder e têm uma última leitura.
    public var sharedAccounts: [SharedAccount]

    public init(
        pools: [Pool: PoolState] = [:],
        lastRefreshAt: Date? = nil,
        lastAttempt: RefreshAttempt? = nil,
        sharedAccounts: [SharedAccount] = []
    ) {
        self.pools = pools
        self.lastRefreshAt = lastRefreshAt
        self.lastAttempt = lastAttempt
        self.sharedAccounts = sharedAccounts
    }

    /// Os pools em que a conta está registada, ela incluída, quando é uma conta
    /// partilhada; vazio quando não é.
    public func pools(sharing account: Account) -> [Pool] {
        sharedAccounts.first {
            $0.provider == account.provider && $0.credentialName == account.credentialName
        }?.pools ?? []
    }
}

/// Uma conta partilhada: o mesmo provider com o mesmo `name` da credencial em
/// mais de um pool. Não se reconhece pelo endereço.
public struct SharedAccount: Hashable, Sendable {
    public let provider: Provider
    public let credentialName: CredentialName
    /// Os pools em que está registada, pela ordem fixa dos pools.
    public let pools: [Pool]

    public init(provider: Provider, credentialName: CredentialName, pools: [Pool]) {
        self.provider = provider
        self.credentialName = credentialName
        self.pools = pools
    }
}
