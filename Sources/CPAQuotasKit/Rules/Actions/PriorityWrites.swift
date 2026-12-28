/// Uma escrita de uma mudança de prioridades: o número novo de uma conta.
public struct PriorityWrite: Hashable, Sendable {
    public let credentialName: CredentialName
    /// O número que a conta tem.
    public let from: Int
    /// O número a escrever.
    public let to: Int

    public init(credentialName: CredentialName, from: Int, to: Int) {
        self.credentialName = credentialName
        self.from = from
        self.to = to
    }
}

extension PoolListing {
    /// Os números a escrever, e por que ordem, para as contas de um provider
    /// ficarem pela ordem escolhida, mexendo o mínimo.
    ///
    /// O degrau de cima fica com o número mais alto que o provider já tem neste
    /// pool, cada degrau seguinte desce 1, e as contas de um mesmo degrau, que
    /// alternam, ficam com o mesmo número. Só entram as contas cujo número muda:
    /// primeiro as que sobem e depois as que descem, para que a meio de uma troca
    /// as contas fiquem a alternar em vez de a ordem se inverter.
    ///
    /// - Parameter steps: a ordem escolhida, do degrau de cima para o de baixo;
    ///   cada degrau traz as contas que alternam entre si.
    /// - Returns: `nil` quando a ordem não tem cada conta do provider uma só vez,
    ///   tem um degrau vazio, ou uma conta não é uma só credencial do pool.
    public func priorityWrites(of provider: Provider, steps: [[CredentialName]]) -> [PriorityWrite]? {
        let registered = accounts.filter { $0.provider == provider }
        var current: [CredentialName: Int] = [:]
        for account in registered {
            // O pedido leva só o `name`: repetido, não se sabe em que conta se escreve.
            guard hasSingleCredential(account.credentialName) else { return nil }
            current[account.credentialName] = account.priority
        }
        let chosen = steps.flatMap { $0 }
        guard let top = current.values.max(),
            steps.allSatisfy({ !$0.isEmpty }),
            chosen.count == current.count,
            Set(chosen) == Set(current.keys)
        else { return nil }

        var rising: [PriorityWrite] = []
        var falling: [PriorityWrite] = []
        for (step, names) in steps.enumerated() {
            let number = top - step
            for name in names {
                guard let from = current[name], from != number else { continue }
                let write = PriorityWrite(credentialName: name, from: from, to: number)
                if number > from { rising.append(write) } else { falling.append(write) }
            }
        }
        return rising + falling
    }
}
