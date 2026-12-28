import Foundation
import Testing

@testable import CPAQuotasKit

// The app with other pools than the examples. Each test sets its own catalog
// with `Pool.$scopedCatalog`: the one of the process stays with the examples.

private func named(_ id: String) -> Pool { Pool(id: id)! }

private let clientA = named("client-a")
private let lab = named("lab2")
private let archive = named("archive")

private func keys(_ pools: [Pool]) -> [Pool: String] {
    Dictionary(uniqueKeysWithValues: pools.map { ($0, "fake-key-\($0.id)") })
}

@Suite("The pool names and the catalog")
struct PoolCatalogTests {
    @Test("A name the CLI accepts is a pool, shown with a capital letter", arguments: [
        ("personal", "Personal"), ("client-a", "Client-a"), ("x", "X"), ("lab2", "Lab2"),
    ])
    func validNames(id: String, name: String) throws {
        let pool = try #require(Pool(id: id))
        #expect(pool.id == id)
        #expect(pool.name == name)
    }

    @Test("Any other name is not a pool", arguments: [
        "", "Work", "2lab", "-lab", "a b", "a_b", "a.b", "../a", "a\n", "é", "aé",
    ])
    func invalidNames(id: String) {
        #expect(Pool(id: id) == nil)
    }

    @Test("The examples are the pools with those names, and the default catalog")
    func examples() {
        #expect(["personal", "work", "studio"].map(Pool.init(id:)) == [.personal, .work, .studio])
        #expect(PoolCatalog().pools == [.personal, .work, .studio])
    }

    @Test("The catalog is set once, in the order given, and can be empty")
    func setOnce() {
        let catalog = PoolCatalog()
        #expect(!catalog.set([lab, clientA, lab]))
        #expect(catalog.pools == Pool.examples)
        #expect(catalog.set([lab, clientA]))
        #expect(!catalog.set([archive]))
        #expect(catalog.pools == [lab, clientA])

        let empty = PoolCatalog()
        #expect(empty.set([]))
        #expect(empty.pools == [])
    }

    @Test("The hashes already saved on disk do not change")
    func savedHashes() {
        #expect(
            AccountIdentity.hash(pool: .work, provider: .claude, credentialName: "claude-ana").hex
                == "c7afebb11d80bc44923d21c2f02e89a0287e2380088ad0db9eb921a0e9455ce7")
        #expect(
            SituationHash.unreachable(.work).hex
                == "4e54254ebe3aefd8b4fd81d4a7d8cb61e4cc47270b82ff9f740bf795e9e388199b75387cc1fc3788")
    }
}

@Suite("Reading any number of pools")
struct ConfiguredPoolsReadTests {
    @Test("Every configured pool is read, in parallel, with its own key", .timeLimit(.minutes(1)), arguments: [1, 2, 5, 9])
    func refreshReadsEveryPool(count: Int) async {
        let pools = (0..<count).map { named("pool-\($0)") }
        let transport = FakeTransport(
            Dictionary(uniqueKeysWithValues: pools.map { ($0, FakeAnswer.listing(oneAccountBody())) }))
        // One request after another would never be answered.
        transport.answerOnlyWhenInFlight(count)
        let reader = ManagementReader(transport: transport, keychain: FakeKeychain(keys(pools)))

        let refresh = await Pool.$scopedCatalog.withValue(pools) { await reader.refresh(at: listingNow) }

        #expect(Set(refresh.reads.keys) == Set(pools))
        #expect(refresh.reads.values.allSatisfy { $0.status == .read })
        #expect(Pool.$scopedCatalog.withValue(pools) { !refresh.incomplete })
        for pool in pools {
            #expect(transport.requests(to: pool).map { $0.headers["Authorization"] } == ["Bearer fake-key-\(pool.id)"])
        }
    }

    @Test("Without configured pools nothing is asked and the refresh fails")
    func noPools() async {
        let transport = FakeTransport()
        let reader = ManagementReader(transport: transport, keychain: FakeKeychain())

        let refresh = await Pool.$scopedCatalog.withValue([]) { await reader.refresh(at: listingNow) }

        #expect(refresh == .failed(.noKeys, attempts: [:]))
        #expect(transport.requests.isEmpty)
    }

    @Test("The rules show the pools and their shared accounts in catalog order")
    func shownInCatalogOrder() {
        let pools = [lab, archive, clientA, .work]
        let listings = pools.map { listing($0, account(pool: $0)) }
        let state = RefreshState(
            pools: Dictionary(
                uniqueKeysWithValues: listings.map {
                    ($0.pool, PoolState(status: .read, lastReading: $0, lastReadAt: queryNow))
                }),
            lastRefreshAt: queryNow)

        Pool.$scopedCatalog.withValue(pools) {
            #expect(state.shownPools(at: queryNow).map(\.pool) == pools)
            #expect(Set(state.levels(at: queryNow).keys) == Set(pools))
            #expect(SharedAccounts.among(listings.reversed()).map(\.pools) == [pools])
        }
    }

    @Test("The Keychain item gives the keys of the configured pools only")
    func keychainItem() {
        let item = FakeKeychainItem(content: "work=fake-w client-a=fake=c Lab2=fake-x archive=fake-a")

        let found = Pool.$scopedCatalog.withValue([clientA, lab, archive]) {
            SystemKeychain(item: item).managementKeys()
        }

        #expect(found == [clientA: ManagementKey("fake=c"), archive: ManagementKey("fake-a")])
    }

    @Test("The contract check reports every configured pool, in catalog order")
    func contractCheck() async {
        let pools = [lab, archive, clientA, .work]
        let transport = FakeTransport(
            Dictionary(uniqueKeysWithValues: pools.map { ($0, FakeAnswer.listing(oneAccountBody())) }))

        let report = await Pool.$scopedCatalog.withValue(pools) {
            await ContractCheck.run(transport: transport, keychain: FakeKeychain(keys(pools)), at: listingNow)
        }

        #expect(report.pools.map(\.pool) == pools)
        #expect(report.passed)
    }

    @Test("A contract check without pools does not pass")
    func contractCheckWithoutPools() async {
        let report = await Pool.$scopedCatalog.withValue([]) {
            await ContractCheck.run(transport: FakeTransport(), keychain: FakeKeychain(), at: listingNow)
        }

        #expect(report.exitCode == 1)
        #expect(report.lines == ["Contract verification failed: no pools configured; run the keys script"])
    }
}

@Suite("The texts with any number of pools")
struct ConfiguredPoolsWordingTests {
    private func impact(_ pools: [Pool], sharedIn: [Pool] = []) -> String {
        Pool.$scopedCatalog.withValue(pools) {
            DisableWording.disableImpact(on: account(pool: .work), serving: [], cannotServe: [], sharedIn: sharedIn)
        }
    }

    @Test("The confirmation says that the other pools are not affected, whatever their number")
    func impactOnOtherPools() {
        #expect(impact([.work]) == "No other pools are configured.")
        #expect(impact([.work, lab]) == "Lab2 is not affected.")
        #expect(impact([lab, .work], sharedIn: [lab]) == "Lab2, where this account also exists, is not affected.")
        #expect(impact([.work, lab, archive, clientA]) == "Lab2, Archive and Client-a are not affected.")
        #expect(
            impact([.work, lab, archive, clientA], sharedIn: [archive])
                == "Archive, where this account also exists, and Lab2 and Client-a are not affected.")
    }

    @Test("A result with no other pool ends after its own sentence")
    func resultWithoutOtherPools() {
        let outcome = ChangeOutcome(
            kind: .done, unchangedPools: [], changedPools: [], unverifiedPools: [], lastReading: listing(.work))
        #expect(DisableWording.result(of: .disable, on: account(pool: .work), outcome).body == "Verified: Work changed.")
    }
}

@Suite("The saved state of a pool that was removed")
struct RemovedPoolTests {
    @Test("The change log still reads, and a new action can be recorded")
    func changeLog() throws {
        try withFakeAppFolder { folder in
            let log = ChangeLogFile(folder: folder)
            func intent(_ pool: Pool) -> ChangeLogEntry {
                ChangeLogEntry(
                    id: UUID(), time: queryNow, pool: pool, provider: .claude, action: .disable,
                    accounts: [ChangeLogAccount(account(pool: pool), after: ChangeLogFields(disabled: true))])
            }
            let (old, new) = (intent(clientA), intent(.work))
            try log.record(old)

            try Pool.$scopedCatalog.withValue([.work]) {
                try log.record(new)
                #expect(try log.entries() == [old, new])
            }
        }
    }

    @Test("Its interrupted action is kept, is not offered and does not hide the others")
    @MainActor func interruptedAction() async throws {
        let bench = InterruptedBench()
        let offered = try await bench.intent(.disable, [("walter@example.com", ChangeLogFields(disabled: true))])
        let kept = try await bench.intent(
            .disable, [("kim@example.org", ChangeLogFields(disabled: true))], in: .studio, minutesAgo: 1)

        let shown = await Pool.$scopedCatalog.withValue([.personal, .work]) {
            #expect(bench.driver.openInterruptedAction())
            return await bench.shown()
        }

        #expect(shown?.entry.id == offered.id)
        #expect(try bench.log.entries().first { $0.id == kept.id }?.outcome == nil)
        #expect(bench.api.listingReads(of: .studio) == 0)

        // The pool is configured again: its action is the latest one.
        let restored = bench.reopened()
        #expect(restored.driver.openInterruptedAction())
        #expect(await restored.shown()?.entry.id == kept.id)
    }

    @Test("Its notices are withdrawn and forgotten, and the memory of the others stays")
    func noticesEnd() throws {
        let gone = account("r…@example.org", pool: .studio, state: .tokenExpired)
        let stays = account("w…@example.com", state: .tokenExpired)
        let both = consulted([.work: .read(listing(.work, stays)), .studio: .read(listing(.studio, gone))])
        var run = SituationRun()
        run.refresh(both)
        #expect(run.refresh(both).send.count == 2)

        let outcome = Pool.$scopedCatalog.withValue([.personal, .work]) {
            run.refresh(consulted([.work: .read(listing(.work, stays))]))
        }

        #expect(outcome.send.isEmpty)
        #expect(outcome.withdraw == [.reauthentication(gone)])
        #expect(outcome.memory?.entries.keys.map(\.self) == [.reauthentication(stays)])
    }

    @Test("A failed refresh ends nothing, even without configured pools")
    func aFailedRefreshKeepsTheMemory() {
        let gone = account(state: .tokenExpired)
        var run = SituationRun()
        run.refresh(workConsulted(gone))
        run.refresh(workConsulted(gone))
        let memory = run.memory

        let outcome = Pool.$scopedCatalog.withValue([]) {
            run.refresh(.failed(.noKeys, attempts: [:]))
        }

        #expect(outcome.memory == memory)
        #expect(outcome.withdraw.isEmpty)
    }

    @Test("Its notice stays while it names an account that still needs a sign-in in another pool")
    func aSharedNoticeStays() {
        let expired = [Pool.personal, .work].map { account(pool: $0, state: .tokenExpired) }
        let both = consulted([.personal: .read(listing(.personal, expired[0])), .work: .read(listing(.work, expired[1]))])
        var run = SituationRun()
        run.refresh(both)
        #expect(run.refresh(both).namedPools == [[.personal, .work]])

        Pool.$scopedCatalog.withValue([.work]) {
            let still = run.refresh(consulted([.work: .read(listing(.work, expired[1]))]))
            #expect(still.send.isEmpty)
            #expect(still.withdraw.isEmpty)

            let ended = run.refresh(consulted([.work: .read(listing(.work, account()))]))
            #expect(ended.withdraw == [.reauthentication(expired[0])])
            #expect(ended.memory?.entries.isEmpty == true)
        }
    }

    @Test("A new quota notice of a shared account replaces the one it held")
    func aQuotaNoticeIsReplaced() throws {
        var run = SituationRun()
        func low(_ remaining: Double, _ pool: Pool) -> Account { quotaAccount(remaining, at: run.now, pool: pool) }
        let first = low(18, .personal)
        let sent = run.refresh(
            consulted([.personal: .read(listing(.personal, first)), .work: .read(listing(.work, low(18, .work)))]))
        let window = try #require(first.windows.first)
        let held = SituationHash.quota(
            pool: .personal, provider: .claude, credentialName: first.credentialName, window: window)
        #expect(sent.send.map(\.id) == [held])

        let second = Pool.$scopedCatalog.withValue([.work]) {
            run.refresh(consulted([.work: .read(listing(.work, low(4, .work)))]))
        }

        #expect(second.thresholds == [.critical])
        #expect(second.namedPools == [[.work]])
        #expect(second.withdraw == [held])
    }

    @Test("With the memory lost, its notices are withdrawn on the starting point")
    @MainActor func orphans() async throws {
        let delivery = FakeNotificationDelivery()
        let gone = SituationHash.unreachable(.studio).hex
        let unread = SituationHash.unreachable(.personal).hex
        for identifier in [gone, unread] {
            try await delivery.deliver(
                AppNotification(identifier: identifier, title: "", body: "", subtitle: nil, playsDefaultSound: false))
        }
        try await withFakeAppFolder { folder in
            await Pool.$scopedCatalog.withValue([.personal, .work]) {
                await NotificationsApp(delivery: delivery, folder: folder)
                    .refresh(consulted([.personal: .unreachable(.timedOut)]))
            }
        }
        #expect(delivery.delivered.map(\.identifier) == [unread])
    }

    @Test("The notification memory keeps the pool that holds a notice")
    func memoryFile() throws {
        try withFakeAppFolder { folder in
            let memory = SituationMemory(entries: [.unreachable(clientA): .init(mark: .named(by: clientA))])
            try SituationMemoryFile(folder: folder).save(memory)
            #expect(Pool.$scopedCatalog.withValue([.work]) { SituationMemoryFile(folder: folder).load() } == memory)
        }
    }
}
