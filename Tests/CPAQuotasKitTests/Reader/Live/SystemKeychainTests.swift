import Foundation
import Synchronization
import Testing

@testable import CPAQuotasKit

// O Keychain verdadeiro nunca é lido aqui: o item é um falso, e as chaves são fictícias.

@Suite("O adaptador do Keychain")
struct SystemKeychainTests {
    @Test("Lê as três chaves do conteúdo do único item")
    func readsTheThreeKeysOfTheOneItem() {
        let item = FakeKeychainItem(content: "personal=fake-key-p work=fake-key-w studio=fake-key-b")

        let keys = SystemKeychain(item: item).managementKeys()

        #expect(
            keys == [
                .personal: ManagementKey("fake-key-p"),
                .work: ManagementKey("fake-key-w"),
                .studio: ManagementKey("fake-key-b"),
            ])
    }

    @Test("Um pool sem chave no item não vem, e uma chave pode ter um sinal de igual")
    func aPoolWithoutAKeyIsAbsent() {
        let item = FakeKeychainItem(content: "work=fake=key== unknown=fake-key studio=")

        #expect(SystemKeychain(item: item).managementKeys() == [.work: ManagementKey("fake=key==")])
    }

    @Test("Sem item no Keychain não há chaves, e passa a haver quando o script as guarda")
    func withoutAnItemThereAreNoKeys() {
        let item = FakeKeychainItem(content: nil)
        let keychain = SystemKeychain(item: item)
        #expect(keychain.managementKeys().isEmpty)

        item.store("work=fake-key-w")

        #expect(keychain.managementKeys() == [.work: ManagementKey("fake-key-w")])
    }

    @Test("O conteúdo do item só volta a ser lido quando o item muda")
    func theContentIsReadAgainOnlyWhenTheItemChanges() {
        let item = FakeKeychainItem(content: "work=fake-key-old")
        let keychain = SystemKeychain(item: item)

        _ = keychain.managementKeys()
        _ = keychain.managementKeys()
        #expect(item.contentReads == 1)

        item.store("work=fake-key-new")

        #expect(keychain.managementKeys() == [.work: ManagementKey("fake-key-new")])
        #expect(item.contentReads == 2)
    }

    @Test("Um acesso recusado não se volta a pedir até o item mudar")
    func aDeniedAccessIsNotAskedAgainUntilTheItemChanges() {
        let item = FakeKeychainItem(content: "work=fake-key-w")
        item.deny()
        let keychain = SystemKeychain(item: item)

        #expect(keychain.managementKeys().isEmpty)
        #expect(keychain.managementKeys().isEmpty)
        // O macOS só mostrou o seu pedido de acesso uma vez.
        #expect(item.contentReads == 1)

        item.allow()
        item.store("work=fake-key-w")

        #expect(keychain.managementKeys() == [.work: ManagementKey("fake-key-w")])
    }

    @Test("Uma leitura que falha por outra razão tenta-se outra vez na consulta seguinte")
    func aFailedReadIsTriedAgain() {
        let item = FakeKeychainItem(content: "work=fake-key-w")
        item.fail()
        let keychain = SystemKeychain(item: item)
        #expect(keychain.managementKeys().isEmpty)

        item.allow()

        #expect(keychain.managementKeys() == [.work: ManagementKey("fake-key-w")])
    }
}

/// Um item do Keychain falso: o conteúdo que o teste lhe der, com a hora da
/// última alteração a andar a cada vez que é guardado.
final class FakeKeychainItem: KeychainItem {
    private enum Access {
        case allowed, denied, failing
    }

    private struct State {
        var content: String?
        var modifiedAt = Date(timeIntervalSince1970: 1_797_422_400)
        var access = Access.allowed
        var contentReads = 0
    }

    private let state: Mutex<State>

    init(content: String?) {
        state = Mutex(State(content: content))
    }

    /// Quantas vezes o conteúdo foi pedido: cada uma pode mostrar o pedido de acesso do macOS.
    var contentReads: Int { state.withLock { $0.contentReads } }

    func store(_ content: String) {
        state.withLock { state in
            state.content = content
            state.modifiedAt = state.modifiedAt.addingTimeInterval(60)
        }
    }

    func deny() { state.withLock { $0.access = .denied } }
    func fail() { state.withLock { $0.access = .failing } }
    func allow() { state.withLock { $0.access = .allowed } }

    func modificationDate() -> Date? {
        state.withLock { $0.content == nil ? nil : $0.modifiedAt }
    }

    func content() -> KeychainItemContent {
        state.withLock { state in
            state.contentReads += 1
            guard let content = state.content else { return .failed }
            switch state.access {
            case .allowed: return .data(Data(content.utf8))
            case .denied: return .denied
            case .failing: return .failed
            }
        }
    }
}
