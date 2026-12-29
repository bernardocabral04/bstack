import Foundation

/// O total do pool: por provider, a soma da quota restante da janela geral de
/// 7 dias das contas do pool que podem servir. Não tem reposição própria, e não
/// há total de todos os pools.
public enum PoolTotal: Hashable, Sendable {
    /// Nenhuma conta do provider pode servir: «No account can serve».
    case noAccountCanServe
    /// Nenhuma conta que pode servir tem número nessa janela: «No reading», sem
    /// número, máximo, símbolo de nível nem relógio. Não sinaliza por quota.
    case noReading
    /// A soma conhecida: «106% of 200%», ou «at least 4% of 200%».
    case sum(Sum)

    public struct Sum: Hashable, Sendable {
        /// A soma da quota restante das contas com número. Pode passar de 100%.
        public let remainingPercent: Double
        /// O máximo possível: 100% por conta que pode servir.
        public let maximumPercent: Double
        /// Há uma conta fora da soma, reposta sem leitura ou sem medição: a soma é
        /// só um mínimo, «at least».
        public let isAtLeast: Bool
        /// A soma tem uma medição antiga: o total leva o relógio.
        public let containsOldReading: Bool

        public init(remainingPercent: Double, maximumPercent: Double, isAtLeast: Bool, containsOldReading: Bool) {
            self.remainingPercent = remainingPercent
            self.maximumPercent = maximumPercent
            self.isAtLeast = isAtLeast
            self.containsOldReading = containsOldReading
        }

        /// O nível do total pelos limiares, sobre a soma tal como é mostrada,
        /// medições antigas incluídas. `nil` num total «at least», que não
        /// sinaliza por quota.
        public var level: QuotaLevel? {
            isAtLeast ? nil : QuotaLevel(remainingPercent: remainingPercent)
        }
    }

    /// O total tal como se escreve.
    public var text: String {
        switch self {
        case .noAccountCanServe:
            "No account can serve"
        case .noReading:
            "No reading"
        case .sum(let sum):
            (sum.isAtLeast ? "at least " : "")
                + "\(CompactNumber.percent(sum.remainingPercent)) of \(CompactNumber.percent(sum.maximumPercent))"
        }
    }
}

extension AccountState {
    /// Só a conta ativa pode servir.
    public var canServe: Bool { self == .active }
}

extension PoolListing {
    /// O total do pool para um provider, à hora dada. `nil` quando o provider não
    /// tem contas neste pool.
    ///
    /// Uma conta que não pode servir sai do total. Uma conta ilegível não está na
    /// listagem: não entra na soma nem no máximo. Uma conta conta uma vez por pool.
    public func total(of provider: Provider, at now: Date) -> PoolTotal? {
        var seen: Set<CredentialName> = []
        let registered = accounts.filter { $0.provider == provider && seen.insert($0.credentialName).inserted }
        guard !registered.isEmpty else { return nil }
        let serving = registered.filter(\.state.canServe)
        guard !serving.isEmpty else { return .noAccountCanServe }

        var remaining = 0.0
        var measured = 0
        var containsOldReading = false
        for account in serving {
            // Sem a janela, ou com ela reposta sem leitura, a conta não tem número.
            guard let window = account.generalSevenDayWindow(at: now), let percent = window.remainingPercent else {
                continue
            }
            remaining += percent
            measured += 1
            if case .old = window.state { containsOldReading = true }
        }
        guard measured > 0 else { return .noReading }
        return .sum(
            PoolTotal.Sum(
                remainingPercent: remaining,
                maximumPercent: Double(serving.count) * 100,
                isAtLeast: measured < serving.count,
                containsOldReading: containsOldReading
            ))
    }
}
