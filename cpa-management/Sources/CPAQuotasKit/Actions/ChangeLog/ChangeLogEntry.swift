import Foundation

/// Uma ação com efeito tal como o registo de alterações a guarda: o que estava
/// antes, o que se pediu e como acabou.
///
/// Não tem chaves, tokens, endereços completos nem medições: de uma conta ficam
/// só o endereço mascarado e o hash que a identifica.
public struct ChangeLogEntry: Hashable, Sendable, Identifiable {
    public let id: UUID
    /// A hora da intenção; numa reautenticação, que só regista o desfecho, a dele.
    public let time: Date
    public let pool: Pool
    public let provider: Provider
    public let action: ChangeLogAction
    /// As contas em que a ação escreve, com os campos que muda antes e depois.
    /// Uma mudança de prioridades traz uma por cada conta cujo número muda.
    public let accounts: [ChangeLogAccount]
    /// Como a ação acabou. `nil` enquanto só a intenção está registada.
    public var outcome: ChangeLogOutcome?

    public init(
        id: UUID,
        time: Date,
        pool: Pool,
        provider: Provider,
        action: ChangeLogAction,
        accounts: [ChangeLogAccount],
        outcome: ChangeLogOutcome? = nil
    ) {
        self.id = id
        self.time = time
        self.pool = pool
        self.provider = provider
        self.action = action
        self.accounts = accounts
        self.outcome = outcome
    }

    /// A ação interrompida: uma intenção sem desfecho. Uma reautenticação nunca o
    /// é: o pool termina ou abandona o início de sessão sozinho.
    public var isInterruptedAction: Bool {
        outcome == nil && action != .reauthenticate
    }
}

/// Os quatro tipos de ação com efeito. O valor de cada caso é o que fica em disco.
public enum ChangeLogAction: String, CaseIterable, Hashable, Sendable {
    case disable
    case enable
    case changePriorities
    case reauthenticate
}

/// Os campos que uma ação com efeito muda numa conta. Um campo a `nil` é um
/// campo em que a ação não mexe.
public struct ChangeLogFields: Hashable, Sendable {
    public let disabled: Bool?
    public let priority: Int?

    public init(disabled: Bool? = nil, priority: Int? = nil) {
        self.disabled = disabled
        self.priority = priority
    }
}

/// Uma conta numa ação registada: quem é, fora da memória da app, e os campos
/// que a ação muda, antes e depois.
public struct ChangeLogAccount: Hashable, Sendable {
    public let maskedAddress: String
    /// O SHA-256 de pool, provider e `name` da credencial.
    public let identityHash: AccountHash
    /// O que a conta tinha antes, nos campos que a ação muda.
    public let before: ChangeLogFields
    /// O que a ação pede.
    public let after: ChangeLogFields

    /// O que fica de uma conta lida do pool. O antes sai dela, só nos campos que
    /// a ação muda; o `name`, o `id` e as medições não entram.
    public init(_ account: Account, after: ChangeLogFields) {
        self.init(
            maskedAddress: account.maskedAddress,
            identityHash: account.identityHash,
            before: ChangeLogFields(
                disabled: after.disabled == nil ? nil : account.state == .disabled,
                priority: after.priority == nil ? nil : account.priority
            ),
            after: after
        )
    }

    /// Só para o que volta do disco: fora desta parte, uma conta do registo
    /// nasce sempre de uma conta lida, e nunca de um endereço dado à mão.
    init(maskedAddress: String, identityHash: AccountHash, before: ChangeLogFields, after: ChangeLogFields) {
        self.maskedAddress = maskedAddress
        self.identityHash = identityHash
        self.before = before
        self.after = after
    }
}

/// O desfecho de uma ação com efeito.
public struct ChangeLogOutcome: Hashable, Sendable {
    /// Como acabou. O valor de cada caso é o que fica em disco.
    public enum Result: String, CaseIterable, Hashable, Sendable {
        /// Feita e verificada.
        case done
        /// Não se fez, e nada da ação ficou no pool por repor: a escrita falhou,
        /// ou não se confirmou e o que a ação podia ter deixado foi reposto. Uma
        /// escrita sem resposta pode ainda ser aplicada depois.
        case notApplied
        /// Falhou ou não se confirmou, e o estado anterior foi reposto.
        case restored
        /// Não foi possível repor o estado anterior.
        case notRestored
        /// O pool alvo não respondeu à leitura depois da escrita: a app não
        /// verificou e não repôs nada (ADR 0021). Não é uma ação interrompida: o
        /// painel mostra o estado real na consulta seguinte.
        case notVerified
        /// Reautenticação: recusa de identidade. O pool não gravou nada.
        case identityRefused
        /// Reautenticação: nenhum início de sessão chegou a tempo.
        case timedOut
        /// Reautenticação: abandonada, com a sessão cancelada no pool.
        case cancelled
        /// Reautenticação: o pool não confirmou a conta, e o browser não abriu.
        case notConfirmed
        /// Reautenticação: qualquer outra falha.
        case failed
        /// Ação interrompida: o utilizador aceitou o estado em que ficou, com
        /// «Keep As Is». A app não volta a perguntar por ela.
        case kept
        /// Ação interrompida ultrapassada: há no registo uma ação posterior no
        /// mesmo pool, com ou sem desfecho, reautenticações incluídas (ask 32).
        /// Fecha-se ao arrancar sem mexer no pool, porque o estado de antes dela
        /// podia desfazer a posterior. A app não volta a perguntar.
        case superseded
    }

    public let result: Result
    public let time: Date

    public init(_ result: Result, at time: Date) {
        self.result = result
        self.time = time
    }
}
