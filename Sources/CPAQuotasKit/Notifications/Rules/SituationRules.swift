import Foundation

/// As regras dos avisos: uma só função pura, que decide a cada consulta de que
/// situações a app avisa e que avisos retira, sem nunca avisar duas vezes da
/// mesma. Não lê o relógio, a rede nem o disco, e não entrega nada.
public enum SituationRules {
    /// O que as regras devolvem de uma consulta.
    public struct Outcome: Hashable, Sendable {
        /// A memória nova. `nil` enquanto a app continuar sem memória: antes da
        /// primeira consulta bem-sucedida.
        public let memory: SituationMemory?
        /// As situações de que avisar, uma por aviso.
        public let send: [Situation]
        /// Os identificadores dos avisos a retirar. Nenhum é de uma situação em
        /// `send`. Retirar um aviso que não está entregue não faz nada.
        public let withdraw: [SituationHash]
    }

    /// Uma reposição que muda isto ou mais é um período novo: o limite é o do aviso do Pushover.
    static let periodTolerance: TimeInterval = 120
    /// Um limiar de quota esquece-se este tempo depois da reposição.
    static let quotaMemory: TimeInterval = 24 * 3600

    /// Aplica as regras a uma consulta.
    ///
    /// Só um pool lido por inteiro confirma ou acaba as situações das suas
    /// contas: um pool que não respondeu, sem acesso ou que respondeu em parte
    /// fica como estava.
    ///
    /// - Parameters:
    ///   - memory: o que já foi avisado. `nil` é a falta de memória: o que
    ///     estiver em curso na primeira consulta bem-sucedida fica registado como
    ///     já avisado, sem aviso (o ponto de partida).
    ///   - refresh: a consulta. Uma consulta falhada não confirma nem acaba nada.
    ///   - now: a hora da consulta.
    public static func apply(memory: SituationMemory?, refresh: Refresh, at now: Date) -> Outcome {
        guard case .succeeded(let reads) = refresh else {
            return Outcome(memory: memory, send: [], withdraw: [])
        }
        let startingPoint = memory == nil
        var pass = Pass(entries: memory?.entries ?? [:], startingPoint: startingPoint, now: now)
        // No ponto de partida regista-se tudo o que a consulta mostra em curso,
        // também o que vem de um pool que respondeu em parte.
        let listings = Pool.allCases.compactMap { pool -> PoolListing? in
            switch reads[pool] {
            case .read(let listing): listing
            case .partial(let listing) where startingPoint: listing
            case .partial, .unreachable, .noAccess, nil: nil
            }
        }
        pass.forget()
        pass.quotaThresholds(SharedReadings.applied(to: listings))
        pass.confirmedSituations(reads, listings: listings)
        pass.endWhatStoppedComing(reads)
        let sent = Set(pass.send.map(\.id))
        return Outcome(
            memory: SituationMemory(entries: pass.entries),
            send: pass.send,
            withdraw: pass.withdraw.subtracting(sent).sorted { $0.hex < $1.hex }
        )
    }

    /// Uma passagem das regras por uma consulta bem-sucedida.
    private struct Pass {
        typealias Entry = SituationMemory.Entry

        var entries: [SituationHash: Entry]
        /// Sem memória, nada avisa: fica tudo registado como já avisado.
        let startingPoint: Bool
        let now: Date
        var send: [Situation] = []
        var withdraw: Set<SituationHash> = []
        /// As situações que esta consulta mostra em curso, fora as de quota.
        var coming: Set<SituationHash> = []
        /// As situações que esta consulta diz que acabaram.
        var over: Set<SituationHash> = []
        /// As situações que esta consulta viu num estado que não as acaba.
        var held: Set<SituationHash> = []

        /// Esquece pelo relógio o limiar de quota, 24 horas depois da reposição,
        /// e a pausa que deixou de vir, na mais tarde entre a hora de fim que o
        /// aviso anunciou e a do seu pool. Retira o aviso
        /// que lá estiver.
        mutating func forget() {
            for (hash, entry) in entries {
                guard let forgetAt = entry.forgetAt, forgetAt < now else { continue }
                switch entry.mark {
                case .notifiedThreshold, .withdrawn:
                    entries[hash] = nil
                    if entry.mark.isDelivered { withdraw.insert(hash) }
                case .seenOnce, .notified, .named, .noticeKept:
                    // Uma pausa avisada que continua a vir só acaba quando deixar de vir.
                    break
                }
            }
        }

        // MARK: - O limiar de quota

        /// Avisa na primeira medição atual que cruza um limiar, uma vez por conta,
        /// janela e limiar em cada período até à reposição. A conta partilhada tem
        /// uma só quota e dá um só aviso, que nomeia os pools onde foi vista.
        ///
        /// - Parameter listings: as listagens que contam, com a conta partilhada a
        ///   levar a mesma medição em todas.
        mutating func quotaThresholds(_ listings: [PoolListing]) {
            for accounts in Self.sharedGroups(listings.flatMap(\.accounts)) {
                for shown in accounts[0].shownWindows(at: now) {
                    guard let threshold = shown.level.flatMap(QuotaThreshold.init) else { continue }
                    quotaThreshold(threshold, window: shown.window, accounts: accounts)
                }
            }
        }

        private mutating func quotaThreshold(_ threshold: QuotaThreshold, window: QuotaWindow, accounts: [Account]) {
            let forgetAt = window.reset.addingTimeInterval(SituationRules.quotaMemory)
            // A mesma conta e janela em cada um dos pools: também naqueles
            // onde esta consulta não a viu, por não terem sido lidos ou por a
            // conta ter saído. É por aqui que o aviso antigo sai sempre.
            let current = Pool.allCases.map { pool in
                SituationHash.quota(
                    pool: pool, provider: accounts[0].provider, credentialName: accounts[0].credentialName,
                    window: window)
            }
            // A removed pool can still hold the delivered notice of this account.
            let removed = entries.keys.filter { $0.isSibling(of: current[0]) && !current.contains($0) }
            let siblings = current + removed.sorted { $0.hex < $1.hex }
            let seen = Set(accounts.map(\.pool))
            let hashes = zip(Pool.allCases, current).filter { seen.contains($0.0) }.map(\.1)
            // O limiar já avisado neste período, em cada pool.
            var previous: [SituationHash: QuotaThreshold] = [:]
            for hash in siblings {
                guard let entry = entries[hash], case .notifiedThreshold(let notified, _) = entry.mark,
                    let previousForgetAt = entry.forgetAt
                else { continue }
                // A regra é a do aviso do Pushover: é o mesmo período se a medição
                // for anterior à reposição já avisada, ou se a reposição mudou
                // pouco. A anunciada pode variar alguns segundos entre medições.
                let previousReset = previousForgetAt.addingTimeInterval(-SituationRules.quotaMemory)
                let samePeriod =
                    window.reading.observedAt < previousReset
                    || abs(window.reset.timeIntervalSince(previousReset)) < SituationRules.periodTolerance
                if samePeriod { previous[hash] = notified }
            }
            let holders = siblings.filter { entries[$0]?.mark.isDelivered == true }
            let gravest: QuotaThreshold = previous.values.contains(.critical) ? .critical : .attention

            let holder: SituationHash?
            if hashes.allSatisfy({ previous[$0] != nil }), gravest.covers(threshold) {
                // Já avisada em todos os pools onde foi vista. Fica um só aviso
                // entregue: o do limiar mais grave.
                holder = holders.first { previous[$0] == gravest } ?? holders.first
                for hash in previous.keys {
                    entries[hash]?.mark = .notifiedThreshold(gravest, holdsNotice: hash == holder)
                }
            } else {
                // Um limiar novo, um período novo, ou outro pool que entrou mais
                // tarde na mesma situação: um aviso novo, com o identificador do
                // primeiro pool onde a conta foi vista. Troca o aviso que lá
                // estiver. O limiar já avisado num pool, neste período, nunca desce.
                holder = hashes[0]
                let notified: QuotaThreshold = gravest.covers(threshold) ? gravest : threshold
                for hash in siblings where hashes.contains(hash) || previous[hash] != nil {
                    entries[hash] = Entry(
                        mark: .notifiedThreshold(previous[hash] == nil ? threshold : notified, holdsNotice: hash == holder),
                        forgetAt: forgetAt)
                }
                if !startingPoint {
                    send.append(
                        Situation(id: hashes[0], kind: .quotaThreshold(threshold, window: window, accounts: accounts)))
                }
            }
            // Os avisos dos outros pools saem, sejam deste período ou de um anterior.
            for hash in holders where hash != holder {
                withdraw.insert(hash)
                if case .notifiedThreshold(let notified, _) = entries[hash]?.mark {
                    entries[hash]?.mark = .notifiedThreshold(notified, holdsNotice: false)
                }
            }
        }

        // MARK: - As situações que se confirmam

        /// A conta a reautenticar, a pausa por modelo e o pool que deixou de
        /// responder: avisam à segunda consulta bem-sucedida seguida em que vêm.
        mutating func confirmedSituations(_ reads: [Pool: PoolRead], listings: [PoolListing]) {
            var inCourse: [InCourse] = []
            for account in listings.flatMap(\.accounts) {
                let reauthentication = SituationHash.reauthentication(account)
                switch account.state {
                case .tokenExpired, .needsReauthentication:
                    inCourse.append(InCourse(hash: reauthentication, forgetAt: nil, subject: .reauthentication(account)))
                case .active, .disabled:
                    over.insert(reauthentication)
                case .unavailable, .error, .unknown:
                    held.insert(reauthentication)
                }
                for pause in account.modelPauses where pause.until > now {
                    inCourse.append(
                        InCourse(
                            hash: .modelPause(account, model: pause.model),
                            forgetAt: pause.until,
                            subject: .modelPause(pause, account)))
                }
            }
            for pool in Pool.allCases {
                switch reads[pool] {
                case .unreachable:
                    inCourse.append(InCourse(hash: .unreachable(pool), forgetAt: nil, subject: .pool(pool)))
                case .read, .partial:
                    // O pool respondeu.
                    over.insert(.unreachable(pool))
                case .noAccess, nil:
                    break
                }
            }

            var confirmed: [InCourse] = []
            // Uma situação conta uma vez por consulta, mesmo que venha repetida.
            for situation in inCourse where coming.insert(situation.hash).inserted {
                switch entries[situation.hash]?.mark {
                case nil where startingPoint:
                    entries[situation.hash] = Entry(mark: .notified, forgetAt: situation.forgetAt)
                case nil:
                    entries[situation.hash] = Entry(mark: .seenOnce)
                case .seenOnce:
                    entries[situation.hash] = Entry(mark: .notified, forgetAt: situation.forgetAt)
                    confirmed.append(situation)
                case .noticeKept:
                    // Voltou, e o aviso que leva o seu identificador continua entregue:
                    // não avisa outra vez.
                    entries[situation.hash]?.mark = .notified
                case .withdrawn(let namedBy?):
                    // Voltou antes da hora anunciada, e o aviso que a nomeava
                    // continua entregue: volta a estar nomeada nele.
                    entries[situation.hash]?.mark = .named(by: namedBy)
                case .notified, .named, .notifiedThreshold, .withdrawn(namedBy: nil):
                    break
                }
            }
            for group in Self.noticeGroups(of: confirmed) {
                // Só a primeira situação dá o identificador ao aviso; as outras são nomeadas nele.
                guard let holder = group[0].hash.pool else { continue }
                for named in group.dropFirst() {
                    entries[named.hash]?.mark = .named(by: holder)
                    // O aviso anuncia uma só hora de fim, a do primeiro pool. Um
                    // pool nomeado não volta a avisar antes dela, nem antes da sua.
                    if let announced = group[0].forgetAt, let own = named.forgetAt {
                        entries[named.hash]?.forgetAt = max(announced, own)
                    }
                }
                send.append(
                    Situation(id: group[0].hash, kind: group[0].subject.kind(naming: group.compactMap(\.subject.account))))
            }
        }

        /// Acaba as situações que deixaram de vir: as que a consulta diz que
        /// acabaram, e as de um pool lido por inteiro que já não as mostra. Um
        /// aviso só sai quando acaba a última situação que nomeia. A pool that is
        /// no longer configured ends its situations: no refresh will read it again.
        mutating func endWhatStoppedComing(_ reads: [Pool: PoolRead]) {
            let readPools = Pool.allCases.filter { if case .read = reads[$0] { true } else { false } }
            for (hash, entry) in entries where !coming.contains(hash) {
                let poolWasRead = readPools.contains(where: hash.isOf) || hash.pool == nil
                switch entry.mark {
                case .seenOnce:
                    // Não veio na consulta seguinte: não se confirma.
                    if over.contains(hash) || poolWasRead { entries[hash] = nil }
                case .notified:
                    guard over.contains(hash) || (poolWasRead && !held.contains(hash)) else { continue }
                    // O aviso fica enquanto nomear outro pool: decide-se a seguir.
                    entries[hash]?.mark = .noticeKept
                case .named(let holder):
                    guard over.contains(hash) || (poolWasRead && !held.contains(hash)) else { continue }
                    entries[hash] = remembered(entry, namedBy: holder)
                case .notifiedThreshold, .withdrawn, .noticeKept:
                    // As duas primeiras só acabam pelo relógio.
                    break
                }
            }
            // O aviso de uma situação acabada sai quando já não nomeia nenhuma em curso.
            for (hash, entry) in entries where entry.mark == .noticeKept {
                // The marks carry the pool of the notice, so this also finds the
                // situations named by the notice of a removed pool.
                let stillNames = entries.contains { other, named in
                    guard case .named(let holder) = named.mark else { return false }
                    return other.isSibling(of: hash) && hash.isOf(holder)
                }
                if stillNames { continue }
                withdraw.insert(hash)
                entries[hash] = remembered(entry, namedBy: nil)
                // As pausas que ele nomeava e que já tinham deixado de vir ficam sem aviso.
                for (other, named) in entries where other.isSibling(of: hash) {
                    guard case .withdrawn(let holder?) = named.mark, hash.isOf(holder) else { continue }
                    entries[other]?.mark = .withdrawn(namedBy: nil)
                }
            }
        }

        /// O que fica de uma situação avisada que acabou: nada, ou, numa pausa, a
        /// lembrança até à mais tarde entre a hora de fim que o aviso anunciou e a
        /// do seu pool.
        private func remembered(_ entry: Entry, namedBy holder: Pool?) -> Entry? {
            guard let forgetAt = entry.forgetAt, forgetAt > now else { return nil }
            return Entry(mark: .withdrawn(namedBy: holder), forgetAt: forgetAt)
        }

        /// Uma situação que a consulta mostra em curso.
        struct InCourse {
            let hash: SituationHash
            /// A hora em que se esquece depois de avisada.
            let forgetAt: Date?
            let subject: Subject
        }

        enum Subject {
            case reauthentication(Account)
            case modelPause(ModelPause, Account)
            case pool(Pool)

            /// O que junta num só aviso as situações confirmadas na mesma consulta.
            var noticeKey: NoticeKey {
                switch self {
                case .reauthentication(let account): .reauthentication(SharedKey(account))
                case .modelPause(let pause, let account): .modelPause(SharedKey(account), model: pause.model)
                case .pool(let pool): .pool(pool)
                }
            }

            var account: Account? {
                switch self {
                case .reauthentication(let account), .modelPause(_, let account): account
                case .pool: nil
                }
            }

            /// O aviso desta situação, a nomear as contas dadas.
            func kind(naming accounts: [Account]) -> Situation.Kind {
                switch self {
                case .reauthentication: .reauthentication(accounts: accounts)
                case .modelPause(let pause, _): .modelPause(pause, accounts: accounts)
                case .pool(let pool): .poolUnreachable(pool)
                }
            }
        }

        enum NoticeKey: Hashable {
            case reauthentication(SharedKey)
            case modelPause(SharedKey, model: String)
            case pool(Pool)
        }

        /// As situações confirmadas nesta consulta, juntas por aviso. A conta
        /// partilhada que se confirma em mais de um pool dá um só aviso, que
        /// nomeia esses pools e leva o identificador do primeiro.
        static func noticeGroups(of confirmed: [InCourse]) -> [[InCourse]] {
            var groups: [[InCourse]] = []
            var index: [NoticeKey: Int] = [:]
            for situation in confirmed {
                if let existing = index[situation.subject.noticeKey] {
                    groups[existing].append(situation)
                } else {
                    index[situation.subject.noticeKey] = groups.count
                    groups.append([situation])
                }
            }
            return groups
        }

        // MARK: - A conta partilhada

        /// As contas juntas por conta partilhada: o mesmo provider com o mesmo
        /// `name` da credencial. Os grupos e as contas de cada um vêm pela ordem
        /// em que as contas são dadas.
        static func sharedGroups(_ accounts: [Account]) -> [[Account]] {
            var groups: [[Account]] = []
            var index: [SharedKey: Int] = [:]
            for account in accounts {
                if let existing = index[SharedKey(account)] {
                    groups[existing].append(account)
                } else {
                    index[SharedKey(account)] = groups.count
                    groups.append([account])
                }
            }
            return groups
        }

        struct SharedKey: Hashable {
            let provider: Provider
            let name: CredentialName

            init(_ account: Account) {
                provider = account.provider
                name = account.credentialName
            }
        }
    }
}
