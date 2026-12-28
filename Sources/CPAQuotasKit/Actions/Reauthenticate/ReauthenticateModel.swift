import Foundation
import Observation

/// O ecrã de reautenticar na janela da ação: a conta com que se tem de entrar,
/// os passos da espera, o campo de colar o endereço quando a porta está
/// ocupada, e os gestos «Cancel» e «Continue».
///
/// É o lugar que o muda, à medida que o início de sessão avança; a janela só o
/// desenha e lhe passa os gestos.
@MainActor
@Observable
public final class ReauthenticateModel: ActionSlotModel {
    /// A conta alvo, como o pool a deu.
    public let account: Account
    /// Os passos da espera, por ordem. Vazios até o pool confirmar a conta.
    public private(set) var steps: [ReauthenticationStep] = []
    /// A porta de retorno ocupada: a janela pede que se cole o endereço.
    /// `nil` enquanto a app recebe o retorno sozinha.
    public private(set) var occupiedPort: Int?
    /// O endereço colado no campo.
    public var pastedAddress = ""

    /// O que o fluxo recebe dos gestos.
    @ObservationIgnored private let gestures: AsyncStream<ReauthenticationEvent>.Continuation?
    /// Diz se um endereço é o retorno desta sessão.
    @ObservationIgnored private var isReturn: (URL) -> Bool = { _ in false }
    /// O utilizador desistiu.
    @ObservationIgnored private(set) var isCancelled = false

    init(account: Account, gestures: AsyncStream<ReauthenticationEvent>.Continuation? = nil) {
        self.account = account
        self.gestures = gestures
    }

    /// Enquanto se verifica, a ação corre: a janela não tem «Cancel».
    public var canCancel: Bool {
        !steps.contains { $0.kind == .verifying }
    }

    /// O campo tem o endereço com que o browser voltou desta sessão: «Continue» entrega-o.
    public var canContinue: Bool {
        occupiedPort != nil && canCancel && Self.address(pastedAddress).map(isReturn) == true
    }

    /// Com o campo à vista e texto colado, Return carrega em «Continue»: é a
    /// única exceção a «Cancel» predefinido (ADR 0012). Sem texto, ou sem campo,
    /// o predefinido volta a ser «Cancel».
    public var continueIsDefault: Bool {
        occupiedPort != nil && canCancel && !Self.trimmed(pastedAddress).isEmpty
    }

    // MARK: - Os gestos

    /// «Cancel», ou o fecho da janela: abandona e cancela a sessão no pool.
    /// Enquanto se verifica não faz nada.
    public func cancel() {
        guard canCancel, !isCancelled else { return }
        isCancelled = true
        gestures?.yield(.cancel)
    }

    /// «Continue»: entrega o endereço colado.
    public func continueWithPastedAddress() {
        guard canContinue, let url = Self.address(pastedAddress) else { return }
        gestures?.yield(.returned(url))
    }

    // MARK: - O que o fluxo lhe diz

    /// O pool confirmou a conta e o browser abriu.
    /// - Parameters:
    ///   - occupiedPort: a porta de retorno, quando está ocupada.
    ///   - isReturn: se um endereço é o retorno desta sessão.
    func browserOpened(secondsLeft: Int, occupiedPort: Int?, isReturn: @escaping (URL) -> Bool) {
        self.occupiedPort = occupiedPort
        self.isReturn = isReturn
        steps = [
            ReauthenticationStep(.confirmed(account.pool), isDone: true),
            ReauthenticationStep(.browserOpened, isDone: true),
            ReauthenticationStep(.waiting(secondsLeft: secondsLeft)),
        ]
    }

    /// O tempo que falta dos 5 minutos.
    func update(secondsLeft: Int) {
        guard let index = steps.firstIndex(where: { if case .waiting = $0.kind { true } else { false } }),
            !steps[index].isDone
        else { return }
        steps[index] = ReauthenticationStep(.waiting(secondsLeft: secondsLeft))
    }

    /// O início de sessão acabou: a app volta a ler os pools.
    func verifying() {
        for index in steps.indices { steps[index].isDone = true }
        steps.append(ReauthenticationStep(.verifying))
    }

    /// O texto colado sem o que vem antes e depois dos espaços.
    private static func trimmed(_ text: String) -> String {
        text.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// Um texto colado, como endereço: o que vem antes e depois dos espaços não conta.
    private static func address(_ text: String) -> URL? {
        let trimmed = trimmed(text)
        guard !trimmed.isEmpty, let url = URL(string: trimmed), url.scheme != nil else { return nil }
        return url
    }
}

/// Um passo da espera do início de sessão: tem uma roda enquanto corre e o
/// visto quando acaba.
public struct ReauthenticationStep: Hashable, Sendable {
    public enum Kind: Hashable, Sendable {
        /// O pool confirmou que o início de sessão está apontado à conta.
        case confirmed(Pool)
        case browserOpened
        /// A espera, com o tempo que falta dos 5 minutos.
        case waiting(secondsLeft: Int)
        /// A leitura dos pools depois do início de sessão.
        case verifying
    }

    public let kind: Kind
    public var isDone: Bool

    public init(_ kind: Kind, isDone: Bool = false) {
        self.kind = kind
        self.isDone = isDone
    }

    /// O passo, como a janela o escreve.
    public var text: String { ReauthenticateWording.step(kind) }
}

/// O que chega ao fluxo enquanto espera pelo início de sessão.
enum ReauthenticationEvent: Sendable {
    /// «Cancel».
    case cancel
    /// O browser voltou à porta de retorno, ou o endereço foi colado.
    case returned(URL)
    /// Passou um segundo.
    case tick
}
