import Foundation

/// As costuras do condutor das ações com efeito. O transporte HTTP e o Keychain
/// chegam dentro do leitor, que tem de ser o mesmo da loja de estado: é nele
/// que vivem as retenções de um pool que rejeitou a chave ou bloqueou o Mac, e
/// as escritas respeitam-nas e alimentam-nas. As outras são o relógio, o registo
/// de alterações e a escuta em localhost. Os adaptadores reais só se criam no
/// ponto de entrada; os testes trocam cada um por um falso.
public struct ActionSeams: Sendable {
    /// O leitor da loja de estado, sobre o transporte HTTP e o Keychain.
    public let reader: ManagementReader
    public let clock: any StoreClock
    public let changeLog: any ChangeLog
    /// A escuta do retorno do início de sessão. `nil` enquanto o ponto de
    /// entrada não tiver quem escute: só a reautenticação a usa.
    public let listener: (any LoopbackListener)?

    public init(
        reader: ManagementReader,
        clock: any StoreClock,
        changeLog: any ChangeLog,
        listener: (any LoopbackListener)?
    ) {
        self.reader = reader
        self.clock = clock
        self.changeLog = changeLog
        self.listener = listener
    }
}
