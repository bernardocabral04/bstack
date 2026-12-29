import Foundation
import Testing

@testable import CPAQuotasKit

@Suite("Os pedidos de uma consulta")
struct RefreshRequestsTests {
    @Test("Uma consulta são três pedidos à listagem das contas, um a cada pool, com a chave desse pool")
    func threeListingRequests() async {
        let (reader, transport, _) = readerWithThreePools()

        _ = await reader.refresh(at: listingNow)

        #expect(transport.requests.count == 3)
        for pool in Pool.allCases {
            let requests = transport.requests(to: pool)
            #expect(requests.count == 1)
            #expect(requests.first?.method == .get)
            #expect(requests.first?.path == "/v8/management/credentials")
            #expect(requests.first?.headers["Authorization"] == "Bearer \(FakeKeychain.allKeys[pool]!)")
        }
    }

    @Test("Os três pedidos correm em paralelo", .timeLimit(.minutes(1)))
    func requestsRunInParallel() async {
        let (reader, transport, _) = readerWithThreePools()
        // Feitos um a seguir ao outro, o primeiro nunca teria resposta.
        transport.answerOnlyWhenInFlight(3)

        let refresh = await reader.refresh(at: listingNow)

        #expect(refresh.failure == nil)
        #expect(transport.requests.count == 3)
    }

    @Test("Cada pedido é cortado aos 5 s")
    func eachRequestIsCutAtFiveSeconds() async {
        let (reader, transport, _) = readerWithThreePools()

        _ = await reader.refresh(at: listingNow)

        #expect(transport.requests.map(\.timeout) == [5, 5, 5])
        #expect(ManagementReader.requestTimeout == 5)
    }

    @Test("O leitor corta ele próprio um pedido que nunca tem resposta, aos 5 s", .timeLimit(.minutes(1)))
    func readerCutsARequestThatNeverAnswers() async {
        let (reader, transport, _) = readerWithThreePools()
        transport.answer(.work, with: .never)

        let clock = ContinuousClock()
        let started = clock.now
        let refresh = await reader.refresh(at: listingNow)
        let elapsed = clock.now - started

        #expect(refresh.reads[.work] == .unreachable(.timedOut))
        #expect(refresh.reads[.personal]?.listing != nil)
        #expect(elapsed >= .seconds(4.9) && elapsed < .seconds(10))
    }

    @Test("O leitor só usa a listagem das contas, também na leitura de um só pool")
    func onlyTheListingIsRead() async {
        let (reader, transport, _) = readerWithThreePools()

        _ = await reader.refresh(at: listingNow)
        _ = await reader.read(.work, at: listingNow)

        #expect(Set(transport.requests.map(\.path)) == ["/v8/management/credentials"])
        #expect(Set(transport.requests.map(\.method)) == [.get])
        #expect(transport.requests(to: .work).count == 2)
    }

    @Test("O que um pedido e uma chave escrevem de si não leva a chave")
    func requestsAndKeysDoNotPrintTheKey() async {
        let (reader, transport, keychain) = readerWithThreePools()

        _ = await reader.refresh(at: listingNow)

        let written = "\(transport.requests) \(String(reflecting: transport.requests)) \(keychain.managementKeys())"
        #expect(!written.contains("fake-key"))
    }
}
