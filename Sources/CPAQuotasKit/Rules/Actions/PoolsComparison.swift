/// O que uma ação com efeito pede a uma conta do pool alvo: os campos que muda.
/// Um campo a `nil` é um campo em que a ação não mexe.
public struct RequestedChange: Hashable, Sendable {
    public let credentialName: CredentialName
    public let disabled: Bool?
    public let priority: Int?

    public init(_ credentialName: CredentialName, disabled: Bool? = nil, priority: Int? = nil) {
        self.credentialName = credentialName
        self.disabled = disabled
        self.priority = priority
    }
}

/// A comparação dos pools antes e depois de uma ação com efeito.
///
/// Olha para as contas que existem, para `disabled` e para `priority`. Não olha
/// para medições, pausas nem tokens, que mudam sozinhos: por isso o resto do
/// estado de uma conta fica de fora.
public struct PoolsComparison: Hashable, Sendable {
    /// Como ficou o pool alvo.
    public enum Target: Hashable, Sendable {
        /// Mudou como pedido, e só nisso.
        case asRequested
        /// Ficou como estava: o que se pediu não se aplicou.
        case asBefore
        /// Ficou de outra maneira: nem como estava, nem como se pediu.
        case other
        /// Não foi lido, antes ou depois: nada se sabe dele.
        case notRead
    }

    public let target: Target
    /// Os outros pools que não mudaram, pela ordem fixa dos pools.
    public let unchangedPools: [Pool]
    /// Os outros pools que mudaram.
    public let changedPools: [Pool]
    /// Os outros pools que não foram lidos antes: ficam fora da comparação.
    public let notReadBefore: [Pool]
    /// Os outros pools lidos antes e que ficaram por ler depois: ficam também
    /// fora da comparação.
    public let notReadAfter: [Pool]

    /// A ação pode dar-se por feita: o alvo mudou como pedido e nenhum outro
    /// pool, lido antes e depois, mudou. Um pool que não foi lido antes, ou que
    /// ficou por ler depois, fica fora da comparação e não a trava: um pool que
    /// não respondeu não diz que mudou. O resultado diz quais são, pelos dois
    /// casos que a comparação expõe.
    public var isConfirmed: Bool {
        target == .asRequested && changedPools.isEmpty
    }

    /// - Parameters:
    ///   - pool: o pool alvo.
    ///   - requested: o que a ação pede a cada conta do alvo. Vazio quando a ação
    ///     não muda `disabled` nem `priority`, como uma reautenticação: aí o alvo
    ///     confirma-se por esses campos não terem mudado.
    ///   - before: as leituras dos pools antes da escrita.
    ///   - after: as leituras dos pools depois da escrita.
    public init(
        target pool: Pool,
        requested: [RequestedChange],
        before: [Pool: PoolRead],
        after: [Pool: PoolRead]
    ) {
        self.target = Self.target(
            before: before[pool]?.listing.map(Snapshot.init),
            after: after[pool]?.listing.map(Snapshot.init),
            requested: requested)

        var unchanged: [Pool] = []
        var changed: [Pool] = []
        var notReadBefore: [Pool] = []
        var notReadAfter: [Pool] = []
        for other in Pool.allCases where other != pool {
            guard let was = before[other]?.listing else {
                notReadBefore.append(other)
                continue
            }
            guard let now = after[other]?.listing else {
                notReadAfter.append(other)
                continue
            }
            if Snapshot(was) == Snapshot(now) { unchanged.append(other) } else { changed.append(other) }
        }
        self.unchangedPools = unchanged
        self.changedPools = changed
        self.notReadBefore = notReadBefore
        self.notReadAfter = notReadAfter
    }

    private static func target(before: Snapshot?, after: Snapshot?, requested: [RequestedChange]) -> Target {
        guard let before, let after else { return .notRead }
        if let expected = before.applying(requested), after == expected { return .asRequested }
        return after == before ? .asBefore : .other
    }
}

/// O que a comparação vê de um pool: as contas que existem, cada uma com
/// `disabled` e `priority`, e quantas ficaram por ler.
private struct Snapshot: Equatable {
    struct Fields: Hashable {
        var disabled: Bool
        var priority: Int
    }

    /// Por `name` da credencial. Um `name` repetido traz os campos de todas as
    /// suas contas, numa ordem que não depende da ordem da resposta.
    var accounts: [CredentialName: [Fields]]
    var unreadableAccountCount: Int

    init(_ listing: PoolListing) {
        var accounts: [CredentialName: [Fields]] = [:]
        for account in listing.accounts {
            accounts[account.credentialName, default: []].append(
                Fields(disabled: account.state == .disabled, priority: account.priority))
        }
        self.accounts = accounts.mapValues { fields in
            fields.sorted { ($0.priority, $0.disabled ? 1 : 0) < ($1.priority, $1.disabled ? 1 : 0) }
        }
        self.unreadableAccountCount = listing.unreadableAccountCount
    }

    /// O pool como ficaria com o que se pediu. `nil` quando um pedido não é para
    /// uma só credencial deste pool: não se sabe o que se esperava.
    func applying(_ requested: [RequestedChange]) -> Snapshot? {
        var expected = self
        for change in requested {
            // A mesma pergunta de `PoolListing.hasSingleCredential`, feita ao retrato.
            guard let fields = expected.accounts[change.credentialName], fields.count == 1 else { return nil }
            var field = fields[0]
            if let disabled = change.disabled { field.disabled = disabled }
            if let priority = change.priority { field.priority = priority }
            expected.accounts[change.credentialName] = [field]
        }
        return expected
    }
}
