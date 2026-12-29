import Foundation

/// A memória dos avisos: o que a app já avisou. É um dado que as regras recebem
/// e devolvem; onde se guarda é de quem as chama.
///
/// Guarda, por situação, só o hash do que a identifica, o que já foi avisado e a
/// hora em que se esquece. Não tem endereços, nomes de modelos nem percentagens.
public struct SituationMemory: Hashable, Sendable {
    public var entries: [SituationHash: Entry]

    public init(entries: [SituationHash: Entry] = [:]) {
        self.entries = entries
    }

    public struct Entry: Hashable, Sendable {
        public var mark: Mark
        /// A hora em que a situação se esquece. Num limiar de quota, 24 horas
        /// depois da reposição; numa pausa por modelo, a mais tarde entre a hora
        /// de fim que o aviso anunciou e a do seu pool, até à qual não volta a
        /// avisar. As outras situações só
        /// acabam pelo que as consultas mostram.
        public var forgetAt: Date?

        public init(mark: Mark, forgetAt: Date? = nil) {
            self.mark = mark
            self.forgetAt = forgetAt
        }
    }

    /// O que já foi avisado de uma situação.
    public enum Mark: Hashable, Sendable {
        /// Veio numa consulta e espera a segunda seguida: ainda não avisou.
        case seenOnce
        /// Já avisou, com um aviso que leva o identificador desta situação.
        case notified
        /// Já avisou, nomeada no aviso de outro pool: a conta partilhada
        /// confirmou-se em mais de um pool na mesma consulta, e o aviso leva o
        /// identificador da mesma situação no pool dado.
        case named(by: Pool)
        /// A situação acabou, mas o aviso que leva o seu identificador nomeia
        /// outro pool onde ela continua: o aviso fica até acabar no último.
        case noticeKept
        /// Já avisou deste limiar de quota.
        /// - Parameter holdsNotice: o aviso entregue leva o identificador desta
        ///   situação. Numa conta partilhada só o de um dos pools o leva; os
        ///   outros ficam avisados pelo mesmo aviso.
        case notifiedThreshold(QuotaThreshold, holdsNotice: Bool)
        /// Uma pausa por modelo que deixou de vir antes da sua hora de esquecer
        /// (`forgetAt`): até essa hora a pausa não volta a avisar.
        /// - Parameter namedBy: o pool do aviso que a nomeava, enquanto esse
        ///   aviso continuar entregue. Se a pausa voltar, volta a ser nomeada
        ///   nele. `nil` quando o seu aviso já saiu.
        case withdrawn(namedBy: Pool?)

        /// Há um aviso entregue com o identificador desta situação.
        var isDelivered: Bool {
            switch self {
            case .notified, .noticeKept: true
            case .notifiedThreshold(_, let holdsNotice): holdsNotice
            case .seenOnce, .named, .withdrawn: false
            }
        }
    }
}
