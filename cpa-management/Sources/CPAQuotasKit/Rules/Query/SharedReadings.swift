import Foundation

/// A conta partilhada tem uma só quota: em cada pool onde está registada mostra a
/// mesma medição, a mais recente de todos os pools.
public enum SharedReadings {
    /// As mesmas listagens, com cada conta a levar, de cada janela, a medição
    /// mais recente entre todos os pools onde a conta está.
    ///
    /// A conta partilhada é o mesmo provider com o mesmo `name` da credencial em
    /// mais de um pool; o endereço não entra. A conta de cada pool continua a ser
    /// a desse pool: só as janelas se partilham.
    public static func applied(to listings: [PoolListing]) -> [PoolListing] {
        var latest: [Key: [String: QuotaWindow]] = [:]
        for account in listings.flatMap(\.accounts) {
            for window in account.windows {
                let name = window.name.lowercased()
                if let kept = latest[Key(account)]?[name], kept.reading.observedAt >= window.reading.observedAt {
                    continue
                }
                latest[Key(account), default: [:]][name] = window
            }
        }
        return listings.map { listing in
            PoolListing(
                pool: listing.pool,
                version: listing.version,
                accounts: listing.accounts.map { account in
                    account.withWindows((latest[Key(account)] ?? [:]).sorted { $0.key < $1.key }.map(\.value))
                },
                unreadableAccountCount: listing.unreadableAccountCount
            )
        }
    }

    private struct Key: Hashable {
        let provider: Provider
        let name: CredentialName

        init(_ account: Account) {
            provider = account.provider
            name = account.credentialName
        }
    }
}
