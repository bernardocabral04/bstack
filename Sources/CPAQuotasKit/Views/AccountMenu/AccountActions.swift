import SwiftUI

/// O que o menu da conta sabe fazer: dizer o que oferece a uma conta e começar
/// a ação escolhida. As vistas não sabem quem conduz as ações nem onde está o
/// que a app leu: é o ponto de entrada que o diz.
public struct AccountActions {
    /// O que o menu oferece a esta conta, pelo que a app sabe agora.
    let offer: @MainActor (Account) -> AccountMenuOffer
    /// O gesto: o utilizador escolheu um comando no menu desta conta.
    let start: @MainActor (AccountCommand, Account) -> Void

    public init(
        offer: @escaping @MainActor (Account) -> AccountMenuOffer,
        start: @escaping @MainActor (AccountCommand, Account) -> Void
    ) {
        self.offer = offer
        self.start = start
    }
}

extension EnvironmentValues {
    /// O menu da conta das linhas do painel. `nil` onde não há ações a oferecer:
    /// a linha fica sem menu, com o lugar do botão reservado na mesma.
    @Entry public var accountActions: AccountActions? = nil
}
