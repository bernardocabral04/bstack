import Foundation
import Testing

@testable import CPAQuotasKit

@Suite("A disciplina das chaves")
struct KeyDisciplineTests {
    @Test("O leitor nunca envia um pedido sem chave")
    func neverAsksWithoutAKey() async {
        let keychain = FakeKeychain([.personal: "fake-key-personal"])
        let (reader, transport, _) = readerWithThreePools(keychain: keychain)

        _ = await reader.refresh(at: listingNow)
        _ = await reader.read(.work, at: listingNow)

        #expect(transport.requests.map(\.pool) == [.personal])
    }

    @Test("Um pool sem chave volta a ser perguntado quando a chave é guardada")
    func asksOnceAKeyIsStored() async {
        let keychain = FakeKeychain([:])
        let (reader, transport, _) = readerWithThreePools(keychain: keychain)
        _ = await reader.refresh(at: listingNow)

        keychain.store("fake-key-work", for: .work)
        let refresh = await reader.refresh(at: listingNow.addingTimeInterval(120))

        #expect(refresh.reads[.work]?.status == .read)
        #expect(transport.requests.map(\.pool) == [.work])
    }

    @Test("O leitor nunca repete uma chave rejeitada, nem na leitura de um só pool")
    func neverRepeatsARejectedKey() async {
        let (reader, transport, _) = readerWithThreePools()
        transport.answer(.work, with: .status(401))
        _ = await reader.refresh(at: listingNow)

        // O pool já aceitaria a chave, mas a app não o sabe sem perguntar.
        transport.answer(.work, with: .listing(oneAccountBody()))
        let later = await reader.refresh(at: listingNow.addingTimeInterval(3600))
        let alone = await reader.read(.work, at: listingNow.addingTimeInterval(7200))

        #expect(later.reads[.work] == .noAccess(.keyRejected))
        #expect(alone == .noAccess(.keyRejected))
        #expect(transport.requests(to: .work).count == 1)
        // Os outros pools continuam a ser perguntados.
        #expect(transport.requests(to: .personal).count == 2)
    }

    @Test("Apagar a chave rejeitada e guardar a mesma não a faz ser enviada outra vez")
    func removingAndRestoringARejectedKeyDoesNotRepeatIt() async {
        let (reader, transport, keychain) = readerWithThreePools()
        transport.answer(.work, with: .status(401))
        _ = await reader.refresh(at: listingNow)

        keychain.store(nil, for: .work)
        let without = await reader.refresh(at: listingNow.addingTimeInterval(120))
        keychain.store("fake-key-work", for: .work)
        let restored = await reader.refresh(at: listingNow.addingTimeInterval(240))

        #expect(without.reads[.work] == .noAccess(.noKey))
        #expect(restored.reads[.work] == .noAccess(.keyRejected))
        #expect(transport.requests(to: .work).count == 1)
    }

    @Test("Um pool que rejeitou a chave volta a ser perguntado quando a chave guardada muda")
    func asksAgainWhenTheStoredKeyChanges() async {
        let (reader, transport, keychain) = readerWithThreePools()
        transport.answer(.work, with: .status(401))
        _ = await reader.refresh(at: listingNow)

        keychain.store("fake-key-work-new", for: .work)
        transport.answer(.work, with: .listing(oneAccountBody()))
        let refresh = await reader.refresh(at: listingNow.addingTimeInterval(120))

        #expect(refresh.reads[.work]?.status == .read)
        #expect(transport.requests(to: .work).map { $0.headers["Authorization"] } == [
            "Bearer fake-key-work", "Bearer fake-key-work-new",
        ])
    }

    @Test("Um pool que bloqueou o Mac só volta a ser perguntado passado o tempo que indicou")
    func asksAgainAfterTheBlock() async {
        let (reader, transport, _) = readerWithThreePools()
        transport.answer(
            .work, with: .status(403, body: "IP banned due to too many failed attempts. Try again in 30m0s"))
        let until = listingNow.addingTimeInterval(1800)
        _ = await reader.refresh(at: listingNow)

        transport.answer(.work, with: .listing(oneAccountBody()))
        let during = await reader.refresh(at: until.addingTimeInterval(-1))
        #expect(during.reads[.work] == .noAccess(.blocked(until: until)))
        #expect(transport.requests(to: .work).count == 1)

        let after = await reader.refresh(at: until)
        #expect(after.reads[.work]?.status == .read)
        #expect(transport.requests(to: .work).count == 2)
    }

    @Test("Trocar a chave guardada durante o bloqueio não faz o pool ser perguntado antes da hora que indicou")
    func aNewKeyDoesNotLiftTheBlock() async {
        let (reader, transport, keychain) = readerWithThreePools()
        transport.answer(
            .work, with: .status(403, body: "IP banned due to too many failed attempts. Try again in 30m0s"))
        let until = listingNow.addingTimeInterval(1800)
        _ = await reader.refresh(at: listingNow)

        keychain.store("fake-key-work-new", for: .work)
        transport.answer(.work, with: .listing(oneAccountBody()))
        let during = await reader.refresh(at: until.addingTimeInterval(-1))
        let alone = await reader.read(.work, at: until.addingTimeInterval(-1))
        #expect(during.reads[.work] == .noAccess(.blocked(until: until)))
        #expect(alone == .noAccess(.blocked(until: until)))
        #expect(transport.requests(to: .work).count == 1)

        // À hora indicada, o pool é perguntado com a chave que estiver guardada.
        let after = await reader.refresh(at: until)
        #expect(after.reads[.work]?.status == .read)
        #expect(transport.requests(to: .work).last?.headers["Authorization"] == "Bearer fake-key-work-new")
    }

    @Test(
        "Um pool sem acesso por outra razão volta a ser perguntado na consulta seguinte, com a mesma chave",
        arguments: [
            (FakeAnswer.status(404), NoAccessReason.managementAPIOff),
            (.status(403, body: #"{"error": "remote management disabled"}"#), .managementAPIOff),
            (.listing(oneAccountBody(), version: "8.0.47"), .oldVersion),
            (.listing(Data("{}".utf8)), .unexpectedResponse),
            // Um estado HTTP que a app não conhece.
            (.status(418), .unexpectedResponse),
        ]
    )
    func otherReasonsAreAskedAgain(answer: FakeAnswer, reason: NoAccessReason) async {
        let (reader, transport, _) = readerWithThreePools()
        transport.answer(.work, with: answer)
        let first = await reader.refresh(at: listingNow)
        #expect(first.reads[.work] == .noAccess(reason))

        // O pool continua assim: cada consulta volta a perguntar-lhe.
        let same = await reader.refresh(at: listingNow.addingTimeInterval(120))
        #expect(same.reads[.work] == .noAccess(reason))
        #expect(transport.requests(to: .work).count == 2)

        // O remédio não muda a chave: a consulta seguinte já lê o pool.
        transport.answer(.work, with: .listing(oneAccountBody()))
        let fixed = await reader.refresh(at: listingNow.addingTimeInterval(240))
        #expect(fixed.reads[.work]?.status == .read)
        #expect(transport.requests(to: .work).map { $0.headers["Authorization"] } == [
            "Bearer fake-key-work", "Bearer fake-key-work", "Bearer fake-key-work",
        ])
    }

    @Test("A leitura de um só pool também volta a perguntar a um pool sem acesso por outra razão")
    func singlePoolReadAsksAgain() async {
        let (reader, transport, _) = readerWithThreePools()
        transport.answer(.work, with: .status(404))
        _ = await reader.refresh(at: listingNow)

        transport.answer(.work, with: .listing(oneAccountBody()))
        let alone = await reader.read(.work, at: listingNow.addingTimeInterval(3))

        #expect(alone.listing?.accounts.count == 1)
        #expect(transport.requests(to: .work).count == 2)
    }

    @Test("A app não lê Retry-After: um 429 volta a ser perguntado na consulta seguinte")
    func retryAfterIsNotRead() async {
        let (reader, transport, _) = readerWithThreePools()
        transport.answer(.work, with: .response(status: 429, headers: ["Retry-After": "3600"], body: Data()))
        let first = await reader.refresh(at: listingNow)

        transport.answer(.work, with: .listing(oneAccountBody()))
        let next = await reader.refresh(at: listingNow.addingTimeInterval(120))

        #expect(first.reads[.work] == .noAccess(.unexpectedResponse))
        #expect(next.reads[.work]?.status == .read)
        #expect(transport.requests(to: .work).count == 2)
    }

    @Test("Com os três pools sem acesso por outra razão, a consulta falhada seguinte volta a perguntar aos três")
    func failedRefreshAsksAgain() async {
        let (reader, transport, _) = readerWithThreePools()
        for pool in Pool.allCases { transport.answer(pool, with: .status(404)) }

        let first = await reader.refresh(at: listingNow)
        let second = await reader.refresh(at: listingNow.addingTimeInterval(120))

        #expect(first.failure == .unexpectedFormat)
        #expect(second.failure == .unexpectedFormat)
        #expect(transport.requests.count == 6)
    }

    @Test("Um pool que deixou de responder é perguntado de novo na consulta seguinte")
    func unreachablePoolIsAskedAgain() async {
        let (reader, transport, _) = readerWithThreePools()
        transport.answer(.work, with: .failure(.timedOut))
        _ = await reader.refresh(at: listingNow)

        transport.answer(.work, with: .listing(oneAccountBody()))
        let refresh = await reader.refresh(at: listingNow.addingTimeInterval(120))

        #expect(refresh.reads[.work]?.status == .read)
    }
}
