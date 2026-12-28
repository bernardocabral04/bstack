/// A costura do Keychain: as chaves de gestão guardadas.
///
/// O leitor pergunta por elas em cada leitura, e é assim que sabe que uma chave
/// guardada mudou. O adaptador real lê o item do Keychain; os testes trocam-no
/// por um falso.
public protocol ManagementKeychain: Sendable {
    /// As chaves guardadas. Um pool sem chave não vem.
    func managementKeys() -> [Pool: ManagementKey]
}

/// A chave de gestão de um pool. Nunca é impressa, registada nem escrita num
/// ficheiro: o que escreve de si num texto não é o valor.
public struct ManagementKey: Hashable, Sendable {
    /// O valor a enviar ao pool. Não o escrever em lado nenhum.
    public let value: String

    public init(_ value: String) {
        self.value = value
    }
}

extension ManagementKey: CustomStringConvertible, CustomDebugStringConvertible, CustomReflectable {
    public var description: String { "<management key>" }
    public var debugDescription: String { description }
    public var customMirror: Mirror { Mirror(self, children: [:], displayStyle: .struct) }
}
