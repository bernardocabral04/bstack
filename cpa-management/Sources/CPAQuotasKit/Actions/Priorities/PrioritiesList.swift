import Foundation
import Observation

/// A lista das prioridades: o ecrã de mudar prioridades. As contas de um
/// provider num pool de cima para baixo, com a preferida em cima, setas para
/// subir e descer cada uma, e uma junta entre cada duas contas seguidas.
///
/// Não tem confirmação à parte: escolher a ordem e carregar em «Change
/// Priorities» aplica-a. Os números não se veem nem se editam: a regra trata deles.
@MainActor
@Observable
public final class PrioritiesList: ActionSlotModel {
    /// O que liga duas contas seguidas da lista.
    public enum Joint: Hashable, Sendable {
        /// A de baixo só serve quando a de cima não pode.
        case then
        /// As duas repartem os pedidos.
        case alternatesWith

        var toggled: Joint {
            switch self {
            case .then: .alternatesWith
            case .alternatesWith: .then
            }
        }
    }

    public let provider: Provider
    public let pool: Pool
    /// As contas do provider, de cima para baixo.
    public private(set) var accounts: [Account]
    /// A junta entre cada conta e a seguinte: uma a menos do que as contas.
    public private(set) var joints: [Joint]

    @ObservationIgnored private let listing: PoolListing
    /// A ordem de agora, em degraus: é com ela que «Change Priorities» se apaga.
    @ObservationIgnored private let current: [Set<CredentialName>]
    @ObservationIgnored private var waiting: CheckedContinuation<[[CredentialName]]?, Never>?
    /// O gesto que chegou antes de alguém esperar por ele.
    @ObservationIgnored private var answered: [[CredentialName]]??

    /// - Parameters:
    ///   - listing: o pool alvo, como foi lido da última vez.
    ///   - provider: o provider cujas contas se ordenam.
    public init(_ listing: PoolListing, provider: Provider) {
        self.listing = listing
        self.provider = provider
        self.pool = listing.pool
        // A ordem em que o painel as mostra: as que têm o mesmo número alternam.
        let accounts = listing.orderedAccounts(of: provider)
        let joints: [Joint] = zip(accounts, accounts.dropFirst()).map { upper, lower in
            upper.priority == lower.priority ? .alternatesWith : .then
        }
        self.accounts = accounts
        self.joints = joints
        self.current = Self.steps(of: accounts, joints: joints).map { Set($0.map(\.credentialName)) }
    }

    // MARK: - As setas e as juntas

    public func canMoveUp(_ index: Int) -> Bool {
        accounts.indices.contains(index) && index > 0
    }

    public func canMoveDown(_ index: Int) -> Bool {
        accounts.indices.contains(index) && index < accounts.count - 1
    }

    /// Sobe a conta um lugar. As juntas ficam onde estão.
    public func moveUp(_ index: Int) {
        guard canMoveUp(index) else { return }
        accounts.swapAt(index, index - 1)
    }

    /// Desce a conta um lugar. As juntas ficam onde estão.
    public func moveDown(_ index: Int) {
        guard canMoveDown(index) else { return }
        accounts.swapAt(index, index + 1)
    }

    /// A junta passa de «then» a «alternates with», ou ao contrário.
    public func toggleJoint(_ index: Int) {
        guard joints.indices.contains(index) else { return }
        joints[index] = joints[index].toggled
    }

    // MARK: - A ordem escolhida

    /// A ordem escolhida, do degrau de cima para o de baixo: cada degrau traz
    /// as contas que alternam entre si.
    public var steps: [[CredentialName]] {
        Self.steps(of: accounts, joints: joints).map { $0.map(\.credentialName) }
    }

    /// Os números a escrever, e por que ordem, para o pool ficar com a ordem
    /// escolhida. Vazio quando a regra não a sabe escrever.
    public var writes: [PriorityWrite] {
        listing.priorityWrites(of: provider, steps: steps) ?? []
    }

    /// «Change Priorities» está aceso: a ordem escolhida não é a de agora, e a
    /// regra sabe escrevê-la. Trocar duas contas que alternam não muda a ordem.
    public var canChange: Bool {
        steps.map(Set.init) != current && !writes.isEmpty
    }

    // MARK: - Os gestos

    /// «Change Priorities»: aplica a ordem escolhida. Apagado, não faz nada.
    public func change() {
        guard canChange else { return }
        answer(steps)
    }

    /// «Cancel», ou o fecho da janela: nada muda.
    public func cancel() {
        answer(nil)
    }

    /// Espera pelo gesto: a ordem escolhida, ou `nil` quando o utilizador desiste.
    func choice() async -> [[CredentialName]]? {
        if let answered {
            self.answered = nil
            return answered
        }
        return await withCheckedContinuation { waiting = $0 }
    }

    private func answer(_ steps: [[CredentialName]]?) {
        if let waiting {
            self.waiting = nil
            waiting.resume(returning: steps)
        } else if answered == nil {
            answered = .some(steps)
        }
    }

    private static func steps(of accounts: [Account], joints: [Joint]) -> [[Account]] {
        guard let first = accounts.first else { return [] }
        var steps: [[Account]] = [[first]]
        for (joint, account) in zip(joints, accounts.dropFirst()) {
            if joint == .alternatesWith { steps[steps.count - 1].append(account) } else { steps.append([account]) }
        }
        return steps
    }
}
