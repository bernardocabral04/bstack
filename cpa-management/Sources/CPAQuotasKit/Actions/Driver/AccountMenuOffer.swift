/// O que o menu da conta mostra a uma conta num pool: os comandos por extenso,
/// os indisponíveis apagados com a razão, e a razão que vale para o pool inteiro
/// uma só vez, no fim.
///
/// Parte do que as regras dizem da conta (`AccountCommands`) e do modo em que a
/// app corre. Não decide se uma ação está disponível: escreve o que as regras
/// decidiram.
public struct AccountMenuOffer: Hashable, Sendable {
    /// O que a app pode oferecer.
    public enum Mode: Hashable, Sendable {
        /// A app corre com dados fictícios: as ações com efeito estão desligadas.
        case sampleData
        /// A app oferece os comandos que algum lugar de ação conduz.
        case live(offered: Set<AccountCommand>)
    }

    /// Um comando do menu.
    public struct Item: Hashable, Sendable, Identifiable {
        public let command: AccountCommand
        /// O comando por extenso, sem símbolo: «Disable…».
        public let title: String
        /// Um comando indisponível fica apagado.
        public let isEnabled: Bool
        /// A razão que vale só para esta conta, por baixo do comando, em letra pequena.
        public let reason: String?
        /// O comando vem depois de um separador.
        public let followsSeparator: Bool

        public var id: AccountCommand { command }
    }

    /// O que as ações com efeito dizem com dados fictícios.
    public static let sampleDataReason = "Unavailable with sample data"

    /// Os comandos, pela ordem do menu.
    public let items: [Item]
    /// A razão que deixa todos os comandos apagados: vem numa linha no fim do menu.
    public let poolReason: String?

    /// Não há nenhum comando a mostrar: a linha não tem menu da conta.
    public var isEmpty: Bool { items.isEmpty }

    public init(_ commands: AccountCommands, mode: Mode) {
        let shown: [OfferedCommand]
        switch mode {
        case .sampleData: shown = commands.commands
        case .live(let offered): shown = commands.commands.filter { offered.contains($0.command) }
        }
        items = shown.enumerated().map { place, offer in
            var isEnabled = offer.isAvailable
            var reason: String?
            if mode == .sampleData {
                isEnabled = false
            } else if case .account(let own) = offer.unavailability {
                reason = own.text(in: commands.pool)
            }
            return Item(
                command: offer.command,
                title: Self.title(of: offer.command),
                isEnabled: isEnabled,
                reason: reason,
                // «Change Priorities…» vem depois de um separador, quando há
                // comandos antes dele.
                followsSeparator: offer.command == .changePriorities && place > 0)
        }
        if shown.isEmpty {
            poolReason = nil
        } else if mode == .sampleData {
            poolReason = Self.sampleDataReason
        } else {
            poolReason = commands.poolReason?.text(in: commands.pool)
        }
    }

    /// O comando por extenso, como o menu da conta o escreve.
    public static func title(of command: AccountCommand) -> String {
        switch command {
        case .reauthenticate: "Reauthenticate…"
        case .disable: "Disable…"
        case .enable: "Enable…"
        case .changePriorities: "Change Priorities…"
        }
    }
}
