/// Reconhece as contas partilhadas: o mesmo provider com o mesmo `name` da
/// credencial em mais de um pool. O endereço não entra: duas identidades com o
/// mesmo endereço não são a mesma conta.
public enum SharedAccounts {
    /// As contas partilhadas entre as listagens dadas, uma por pool, pela ordem
    /// dos providers e do `name`.
    public static func among(_ listings: [PoolListing]) -> [SharedAccount] {
        var pools: [Key: Set<Pool>] = [:]
        for listing in listings {
            for account in listing.accounts {
                pools[Key(provider: account.provider, name: account.credentialName), default: []].insert(listing.pool)
            }
        }
        return
            pools
            .filter { $0.value.count > 1 }
            .map { key, pools in
                SharedAccount(
                    provider: key.provider,
                    credentialName: key.name,
                    pools: Pool.allCases.filter(pools.contains)
                )
            }
            .sorted { left, right in
                let providers = Provider.allCases
                let (a, b) = (providers.firstIndex(of: left.provider)!, providers.firstIndex(of: right.provider)!)
                return a != b ? a < b : left.credentialName.value < right.credentialName.value
            }
    }

    private struct Key: Hashable {
        let provider: Provider
        let name: CredentialName
    }
}
