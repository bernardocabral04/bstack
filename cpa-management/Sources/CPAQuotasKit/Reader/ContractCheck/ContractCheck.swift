import Foundation

/// A verificação do contrato: lê os pools e confere a versão e os nomes e os
/// tipos dos campos que a app lê.
///
/// É o que o modo `--verify-contract` chama. Faz o mesmo pedido que a consulta,
/// com o mesmo corte, e nunca pede a um pool sem chave. Não guarda nada, e o que
/// devolve só tem nomes e tipos: nenhum valor sai de um pool. Um pool que foi
/// lido e falha o contrato falha a verificação; um pool que não foi lido dá só
/// um aviso.
public enum ContractCheck {
    /// - Parameter now: a hora da leitura.
    public static func run(
        transport: any ManagementTransport,
        keychain: any ManagementKeychain,
        at now: Date
    ) async -> ContractReport {
        let keys = keychain.managementKeys()
        let pools = Pool.allCases
        // Os pedidos correm em paralelo, como numa consulta.
        let checks = await withTaskGroup(of: (Pool, PoolContractCheck).self) { group in
            for pool in pools {
                group.addTask { (pool, await check(pool, key: keys[pool], on: transport, at: now)) }
            }
            var checks: [Pool: PoolContractCheck] = [:]
            for await (pool, check) in group { checks[pool] = check }
            return checks
        }
        return ContractReport(pools: pools.compactMap { checks[$0] })
    }

    private static func check(
        _ pool: Pool, key: ManagementKey?, on transport: any ManagementTransport, at now: Date
    ) async -> PoolContractCheck {
        // Sem chave não há pedido.
        guard let key else { return PoolContractCheck(pool: pool, outcome: .notRead(.noAccess(.noKey))) }

        let response: ManagementResponse
        switch await ManagementReader.cut(ManagementReader.listingRequest(to: pool, key: key), on: transport) {
        case .success(let answer): response = answer
        case .failure(.timedOut): return PoolContractCheck(pool: pool, outcome: .notRead(.noAnswer(.timedOut)))
        case .failure(.noConnection):
            return PoolContractCheck(pool: pool, outcome: .notRead(.noAnswer(.noConnection)))
        }

        // Só uma resposta aceite traz a listagem. Qualquer outra diz porque é que
        // o pool não foi lido, pela mesma leitura que a consulta faz dela.
        guard response.status == 200 else {
            switch ManagementReader.classify(response, from: pool, at: now) {
            case .failed(let noAnswer):
                return PoolContractCheck(pool: pool, outcome: .notRead(.noAnswer(noAnswer)))
            case .noAccess(let reason):
                return PoolContractCheck(pool: pool, outcome: .notRead(.noAccess(reason)))
            case .read, .partial:
                return PoolContractCheck(pool: pool, outcome: .notRead(.noAccess(.unexpectedResponse)))
            }
        }
        return ListingContract.check(response, from: pool, at: now)
    }
}
