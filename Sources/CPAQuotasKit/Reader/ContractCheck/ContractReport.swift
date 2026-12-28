/// O que a verificação do contrato encontrou nos pools. Só tem nomes e
/// tipos: nenhum valor de um pool, e nenhuma chave.
public struct ContractReport: Hashable, Sendable {
    /// Os pools, pela ordem fixa.
    public let pools: [PoolContractCheck]

    public init(pools: [PoolContractCheck]) {
        self.pools = pools
    }

    /// Os pools que foram lidos e falharam o contrato.
    public var failedPools: [Pool] {
        pools.compactMap { check in
            if case .fails = check.outcome { check.pool } else { nil }
        }
    }

    /// Passa quando nenhum pool lido falha o contrato. Um pool sem chave, que
    /// não responde ou que não diz a versão só avisa. With no pool configured
    /// nothing was verified, and it does not pass.
    public var passed: Bool { !pools.isEmpty && failedPools.isEmpty }

    /// O código de saída do modo `--verify-contract`: 0 ou 1.
    public var exitCode: Int32 { passed ? 0 : 1 }

    /// O que o modo `--verify-contract` imprime, linha a linha.
    public var lines: [String] {
        var lines: [String] = []
        for check in pools {
            let name = check.pool.name
            switch check.outcome {
            case .conforms:
                lines.append("\(name): contract OK")
            case .unknownVersion:
                lines.append("\(name): contract OK")
                lines.append(
                    "  warning: \(name) gave no CLIProxyAPI version; actions with effect will be unavailable in \(name)"
                )
            case .fails(let mismatches):
                lines.append("\(name): contract FAILED")
                for mismatch in mismatches {
                    lines.append(
                        "  mismatch: \(mismatch.field): expected \(mismatch.expected), found \(mismatch.found)")
                }
            case .notRead(let reason):
                lines.append("\(name): not read")
                lines.append("  warning: \(reason.warning(for: check.pool))")
            }
            for field in check.fields {
                lines.append("  \(field.name): \(field.types.joined(separator: ", "))")
            }
        }
        if passed {
            lines.append("Contract verification passed")
        } else if pools.isEmpty {
            lines.append("Contract verification failed: no pools configured; run the keys script")
        } else {
            lines.append("Contract verification failed: \(failedPools.map(\.name).joined(separator: ", "))")
        }
        return lines
    }
}

/// O que a verificação do contrato encontrou num pool.
public struct PoolContractCheck: Hashable, Sendable {
    public enum Outcome: Hashable, Sendable {
        /// Foi lido, e a versão e os campos conferem.
        case conforms
        /// Foi lido e os campos conferem, mas é um pool de versão desconhecida:
        /// não disse a versão, ou disse-a numa forma que a app não sabe ler.
        /// Avisa e passa.
        case unknownVersion
        /// Foi lido e falha o contrato.
        case fails([ContractMismatch])
        /// Não foi lido: dá só um aviso.
        case notRead(NotRead)
    }

    /// Porque é que um pool não foi lido.
    public enum NotRead: Hashable, Sendable {
        /// A app não o consegue ler por uma razão do seu lado.
        case noAccess(NoAccessReason)
        /// O pool não respondeu.
        case noAnswer(NoAnswer)
    }

    public let pool: Pool
    public let outcome: Outcome
    /// Os campos do contrato que vieram, com os tipos com que vieram.
    public let fields: [ContractField]

    public init(pool: Pool, outcome: Outcome, fields: [ContractField] = []) {
        self.pool = pool
        self.outcome = outcome
        self.fields = fields
    }
}

/// Um campo do contrato, pelo nome, e os tipos com que veio nas contas do pool.
public struct ContractField: Hashable, Sendable {
    public let name: String
    public let types: [String]
}

/// Um campo que não veio como o contrato o lê: o nome, o tipo esperado e o que veio.
public struct ContractMismatch: Hashable, Sendable {
    public let field: String
    public let expected: String
    public let found: String

    public init(field: String, expected: String, found: String) {
        self.field = field
        self.expected = expected
        self.found = found
    }
}

extension PoolContractCheck.NotRead {
    /// O aviso de um pool que não foi lido. Não diz até quando dura um bloqueio:
    /// a hora é um valor que veio do pool.
    fileprivate func warning(for pool: Pool) -> String {
        let name = pool.name
        return switch self {
        case .noAccess(.noKey): "no management key stored for \(name); run the keys script"
        case .noAccess(.keyRejected): "\(name) rejected the stored management key"
        case .noAccess(.blocked): "\(name) blocked this Mac after failed authentications"
        case .noAccess(.managementAPIOff): "the management API of \(name) is off"
        case .noAccess(.oldVersion), .noAccess(.unexpectedResponse):
            "\(name) gave an answer the app does not know"
        case .noAnswer(.timedOut): "\(name) did not answer in time"
        case .noAnswer(.noConnection): "no connection to \(name)"
        case .noAnswer(.serverError): "\(name) answered with a server error"
        }
    }
}
