/// O lugar de reautenticar uma conta: um início de sessão apontado a ela, no
/// browser do Mac, sem confirmação além do gesto (ADR 0007, 0009 e 0012).
///
/// Conduz «Reauthenticate…» só quando tem quem abra o browser, que é um
/// adaptador real e só o ponto de entrada cria. Sem ele o comando não se
/// oferece na app.
public struct ReauthenticateSlot: ActionSlot {
    private let browser: (any BrowserOpener)?

    /// Um lugar sem quem abra o browser: não conduz nenhum comando.
    public init() {
        browser = nil
    }

    /// - Parameter browser: quem abre o endereço do início de sessão.
    public init(browser: any BrowserOpener) {
        self.browser = browser
    }

    public var commands: Set<AccountCommand> { browser == nil ? [] : [.reauthenticate] }

    public func run(_ command: AccountCommand, in run: ActionRun) async -> ActionEnd {
        guard command == .reauthenticate, let browser else { return .closed }
        return await ReauthenticationFlow(run: run, browser: browser).perform()
    }
}
