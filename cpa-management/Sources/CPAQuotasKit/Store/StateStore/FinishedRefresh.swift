import Foundation

/// Uma consulta que acabou, tal como a loja de estado a diz a quem a segue.
public struct FinishedRefresh: Hashable, Sendable {
    /// O que a consulta deu.
    public let refresh: Refresh
    /// A hora a que acabou: a de «Updated …» ou a de «Refresh failed …».
    public let at: Date
    /// A hora da primeira consulta a que cada pool deixou de responder, para os
    /// pools que continuam sem responder. Uma consulta falhada não a muda.
    public let unreachableSince: [Pool: Date]

    public init(refresh: Refresh, at: Date, unreachableSince: [Pool: Date]) {
        self.refresh = refresh
        self.at = at
        self.unreachableSince = unreachableSince
    }
}
