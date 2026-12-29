import Foundation
import Observation

/// A loja de estado: guarda o que a app leu, só em memória, e decide quando se
/// consulta.
///
/// Guarda a última leitura de cada pool, a medição mais recente já vista de cada
/// janela de cada conta e o resultado da última tentativa. Consulta quando o
/// painel abre, de 2 em 2 minutos em fundo, a pedido e quando o Mac acorda, e
/// nunca corre duas leituras ao mesmo tempo. As suas costuras de teste são o
/// relógio e o leitor.
@MainActor
@Observable
public final class StateStore {
    /// A cadência das consultas em fundo, em segundos.
    public static let refreshInterval: TimeInterval = 120

    /// Os segundos, depois de uma consulta acabar, em que um pedido do botão ou
    /// da abertura do painel não lança outra.
    public static let requestInterval: TimeInterval = 10

    /// O que a loja diz a um pedido de consulta do botão ou da abertura do painel.
    public enum RequestAnswer: Hashable, Sendable {
        /// O pedido lançou uma consulta.
        case started
        /// Já há uma leitura em curso: não corre outra ao mesmo tempo.
        case alreadyRunning
        /// A última consulta acabou há menos de 10 s: o pedido não lança outra
        /// até à hora dada.
        case withinInterval(until: Date)
    }

    /// O que a loja sabe. Depois de arrancar está vazio até à primeira consulta.
    public private(set) var state = RefreshState()

    /// A hora até à qual um pedido do botão ou da abertura do painel não lança
    /// uma consulta. `nil` enquanto nenhuma consulta acabou.
    public private(set) var requestsHeldUntil: Date?

    /// Há uma consulta em curso: do momento em que começa até o que veio ficar
    /// guardado. A leitura só do pool alvo de uma ação não é uma consulta.
    public private(set) var isRefreshing = false

    /// Chamado a cada disparo da cadência em fundo, com os segundos que ele se
    /// atrasou em relação aos 2 minutos esperados. É por aqui que o ponto de
    /// entrada deixa no registo se o macOS atrasa a cadência.
    @ObservationIgnored public var onCadenceFire: (@MainActor (TimeInterval) -> Void)?

    /// Chamado quando uma consulta acaba, falhada ou não, já com o que veio
    /// guardado: é por aqui que os avisos seguem cada consulta. A leitura só do
    /// pool alvo de uma ação não é uma consulta e não chega aqui.
    @ObservationIgnored public var onRefreshFinished: (@MainActor (FinishedRefresh) -> Void)?

    @ObservationIgnored private let reader: any PoolReader
    @ObservationIgnored private let clock: any StoreClock

    /// A leitura em curso. Só há uma de cada vez.
    @ObservationIgnored private var running: Task<Void, Never>?
    /// Quantas consultas já começaram: diz se uma começou depois de o Mac acordar.
    @ObservationIgnored private var refreshesStarted = 0
    /// A cadência em fundo. `nil` antes de arrancar e enquanto o Mac está suspenso.
    @ObservationIgnored private var cadence: Task<Void, Never>?

    /// A última leitura de cada pool, tal como o leitor a deu.
    @ObservationIgnored private var lastListings: [Pool: PoolListing] = [:]
    @ObservationIgnored private var lastReadAt: [Pool: Date] = [:]
    @ObservationIgnored private var statuses: [Pool: PoolReadStatus] = [:]
    /// A hora da primeira leitura a que cada pool deixou de responder, enquanto
    /// não voltar a responder.
    @ObservationIgnored private var unreachableSince: [Pool: Date] = [:]
    /// As contas de cada pool, pela última leitura que o disse. É por aqui que se
    /// sabe que uma conta saiu do pool.
    @ObservationIgnored private var members: [Pool: Set<AccountKey>] = [:]
    /// A medição mais recente já vista de cada janela de cada conta, pelo nome da
    /// janela em minúsculas. Uma conta partilhada tem uma só entrada, e por isso
    /// a mesma medição em todos os pools onde está.
    @ObservationIgnored private var latestWindows: [AccountKey: [String: QuotaWindow]] = [:]

    public init(reader: any PoolReader, clock: any StoreClock) {
        self.reader = reader
        self.clock = clock
    }

    // MARK: - Quando se consulta

    /// Arranca a cadência: consulta já e depois de 2 em 2 minutos.
    public func start() {
        startCadence(after: nil)
    }

    /// - Parameter mark: quando vem, a primeira consulta tem de ter começado
    ///   depois de `refreshesStarted` valer isto; uma que já corria não serve.
    private func startCadence(after mark: Int?) {
        cadence?.cancel()
        cadence = Task { [weak self, clock] in
            var mark = mark
            while !Task.isCancelled {
                // A loja só fica presa enquanto consulta, não enquanto espera.
                guard await self?.scheduledRefresh(after: mark) != nil else { return }
                mark = nil
                let waitingSince = clock.now
                do { try await clock.sleep(for: Self.refreshInterval) } catch { return }
                let delay = clock.now.timeIntervalSince(waitingSince) - Self.refreshInterval
                self?.onCadenceFire?(delay)
            }
        }
    }

    /// O painel abriu: pede uma consulta.
    @discardableResult
    public func panelDidOpen() -> RequestAnswer {
        requestRefresh()
    }

    /// O botão de atualizar: pede uma consulta.
    @discardableResult
    public func refreshNow() -> RequestAnswer {
        requestRefresh()
    }

    /// O Mac vai suspender: a cadência para.
    public func macWillSleep() {
        cadence?.cancel()
        cadence = nil
    }

    /// O Mac acordou: consulta e retoma a cadência. Uma consulta que vinha de
    /// antes de suspender não serve: acaba, e só depois corre a do acordar.
    public func macDidWake() {
        startCadence(after: refreshesStarted)
    }

    // MARK: - As leituras de uma ação com efeito

    /// A leitura dos pools feita por uma ação com efeito. Corre sempre:
    /// espera por uma leitura em curso e não segue a regra dos 10 s. É uma
    /// consulta como as outras.
    @discardableResult
    public func refreshForAction() async -> Refresh {
        await afterRunning(isRefresh: true) { await self.refresh() }
    }

    /// A leitura só do pool alvo, antes de uma ação escrever. Corre sempre, e
    /// espera por uma leitura em curso. Atualiza esse pool e não conta como consulta.
    /// Sem resposta do pool, a leitura falhou e a loja fica como estava.
    @discardableResult
    public func readForAction(_ pool: Pool) async -> PoolReadAttempt {
        await afterRunning(isRefresh: false) {
            let attempt = await self.reader.read(pool, at: self.clock.now)
            switch attempt {
            case .read, .partial, .noAccess:
                self.record(PoolRead(attempt), of: pool, at: self.clock.now)
                self.publish()
            case .failed:
                // Sem outro pool lido não se diz que o pool deixou de responder:
                // a leitura falhou, e o pool fica como estava.
                break
            }
            return attempt
        }
    }

    // MARK: - Uma leitura de cada vez

    private func requestRefresh() -> RequestAnswer {
        guard running == nil else { return .alreadyRunning }
        if let until = requestsHeldUntil, clock.now < until { return .withinInterval(until: until) }
        startRefresh()
        return .started
    }

    /// A consulta da cadência e do acordar: junta-se à consulta em curso ou, não
    /// havendo nenhuma, lança a sua. Uma leitura do pool alvo de uma ação não é
    /// uma consulta: espera por ela e consulta a seguir.
    /// - Parameter mark: a consulta do acordar só se junta a uma que tenha
    ///   começado depois dele; pela que vinha de antes espera, e lança outra.
    private func scheduledRefresh(after mark: Int?) async {
        while let running, !isRefreshing || refreshesStarted == mark { await running.value }
        // Uma cadência parada enquanto esperava já não consulta: o Mac suspendeu.
        guard !Task.isCancelled else { return }
        if running == nil, mark == nil || refreshesStarted == mark { startRefresh() }
        await running?.value
    }

    /// Lança uma consulta. Só se chama sem nenhuma leitura em curso.
    private func startRefresh() {
        begin(isRefresh: true) { await self.refresh() }
    }

    /// Uma consulta: lê os pools e guarda o que veio.
    private func refresh() async -> Refresh {
        let refresh = await reader.refresh(at: clock.now)
        apply(refresh)
        return refresh
    }

    /// Espera pela leitura em curso e só depois corre a sua.
    private func afterRunning<Value: Sendable>(
        isRefresh: Bool,
        _ read: @escaping @MainActor () async -> Value
    ) async -> Value {
        while let running { await running.value }
        return await begin(isRefresh: isRefresh, read).value
    }

    /// Começa uma leitura. Só se chama sem nenhuma em curso. A leitura em curso e
    /// o que ela é escrevem-se e apagam-se no mesmo passo: quem espera nunca vê
    /// uma sem a outra.
    @discardableResult
    private func begin<Value: Sendable>(
        isRefresh: Bool,
        _ read: @escaping @MainActor () async -> Value
    ) -> Task<Value, Never> {
        precondition(running == nil, "duas leituras ao mesmo tempo")
        let work = Task { @MainActor in
            let value = await read()
            self.running = nil
            self.isRefreshing = false
            return value
        }
        running = Task { _ = await work.value }
        isRefreshing = isRefresh
        if isRefresh { refreshesStarted += 1 }
        return work
    }

    // MARK: - O que fica de uma leitura

    private func apply(_ refresh: Refresh) {
        let now = clock.now
        requestsHeldUntil = now.addingTimeInterval(Self.requestInterval)
        // Uma consulta falhada deixa as últimas leituras e a hora da última
        // atualização. Um pool sem acesso fica com esse estado, para a faixa
        // dizer a razão; um que não respondeu fica como estava: sem nenhum pool
        // lido não se diz que um pool deixou de responder.
        if case .failed(let failure, let attempts) = refresh {
            for pool in Pool.allCases {
                if case .noAccess(let reason) = attempts[pool] { record(.noAccess(reason), of: pool, at: now) }
            }
            publish()
            state.lastAttempt = .failed(failure, at: now)
        } else {
            for pool in Pool.allCases {
                if let read = refresh.reads[pool] { record(read, of: pool, at: now) }
            }
            publish()
            state.lastRefreshAt = now
            state.lastAttempt = .succeeded(at: now, incomplete: refresh.incomplete)
        }
        onRefreshFinished?(FinishedRefresh(refresh: refresh, at: now, unreachableSince: unreachableSince))
    }

    private func record(_ read: PoolRead, of pool: Pool, at now: Date) {
        statuses[pool] = read.status
        // Desde quando o pool não responde: a primeira leitura sem resposta
        // fica, e qualquer resposta, mesmo a de um pool sem acesso, apaga-a.
        if case .unreachable = read {
            unreachableSince[pool] = unreachableSince[pool] ?? now
        } else {
            unreachableSince[pool] = nil
        }
        let listing: PoolListing
        switch read {
        case .read(let read), .partial(let read):
            listing = read
        case .unreachable, .noAccess:
            // Um pool que não foi lido fica com a sua última leitura guardada, e
            // as suas contas não saíram do pool. O que dela se mostra é de `publish`.
            return
        }
        lastListings[pool] = listing
        lastReadAt[pool] = now
        // Quem está no pool. Com uma conta ilegível não se sabe quem saiu deste
        // pool: ninguém sai dele até o pool ser lido por inteiro.
        let present = Set(listing.accounts.map(AccountKey.init))
        members[pool] = listing.unreadableAccountCount == 0 ? present : present.union(members[pool] ?? [])
        for account in listing.accounts {
            for window in account.windows {
                let name = window.name.lowercased()
                if let kept = latestWindows[AccountKey(account)]?[name],
                    kept.reading.observedAt >= window.reading.observedAt
                {
                    continue
                }
                latestWindows[AccountKey(account), default: [:]][name] = window
            }
        }
    }

    /// Refaz o que a loja mostra a partir do que guarda.
    private func publish() {
        // Uma conta que saiu de todos os pools leva consigo as suas medições.
        let present = members.values.reduce(into: Set<AccountKey>()) { $0.formUnion($1) }
        latestWindows = latestWindows.filter { present.contains($0.key) }

        var pools: [Pool: PoolState] = [:]
        for (pool, status) in statuses {
            pools[pool] = PoolState(
                status: status,
                lastReading: shownListing(of: pool).map(withLatestWindows),
                lastReadAt: shownListing(of: pool) == nil ? nil : lastReadAt[pool]
            )
        }
        state.pools = pools
        // A conta partilhada reconhece-se entre os pools que mostram contas.
        state.sharedAccounts = SharedAccounts.among(Pool.allCases.compactMap(shownListing))
    }

    /// A última leitura de um pool, quando ele mostra contas: lido, lido em parte,
    /// ou sem responder e já lido antes. Um pool sem acesso não mostra contas: a
    /// sua última leitura fica guardada e não se publica enquanto ele estiver assim.
    private func shownListing(of pool: Pool) -> PoolListing? {
        switch statuses[pool] {
        case .read, .partial, .unreachable: lastListings[pool]
        case .noAccess, nil: nil
        }
    }

    /// A leitura de um pool com a medição mais recente já vista de cada janela.
    private func withLatestWindows(_ listing: PoolListing) -> PoolListing {
        PoolListing(
            pool: listing.pool,
            version: listing.version,
            accounts: listing.accounts.map { account in
                account.withWindows((latestWindows[AccountKey(account)] ?? [:]).sorted { $0.key < $1.key }.map(\.value))
            },
            unreadableAccountCount: listing.unreadableAccountCount
        )
    }
}

/// Uma conta, seja em que pool for: o provider e o `name` da credencial. Dois
/// pools com a mesma chave têm a mesma conta partilhada.
private struct AccountKey: Hashable {
    let provider: Provider
    let name: CredentialName

    init(_ account: Account) {
        provider = account.provider
        name = account.credentialName
    }
}
