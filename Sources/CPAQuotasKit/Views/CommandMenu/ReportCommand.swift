/// Como o menu de comandos mostra «Open Report».
///
/// O relatório corre o `cpa-status` do CLI de gestão, que lê os pools reais. Com
/// dados fictícios e no ensaio a app não chega a nenhum pool (ADR 0016), por
/// isso aí o comando fica apagado, com a razão das ações com efeito. Sem o
/// comando de relatório instalado não aparece, em nenhum modo (QRY-1).
public enum ReportCommand: Hashable, Sendable {
    /// Não aparece: o comando de relatório não está instalado neste Mac.
    case hidden
    /// Aparece e abre o relatório.
    case available
    /// Aparece apagado, com a razão por baixo.
    case unavailable(reason: String)

    /// - Parameters:
    ///   - commandInstalled: se `~/.local/bin/cpa-status` existe e é executável.
    ///   - isSampleData: se a app corre com dados fictícios ou em ensaio.
    public init(commandInstalled: Bool, isSampleData: Bool) {
        if !commandInstalled {
            self = .hidden
        } else if isSampleData {
            self = .unavailable(reason: AccountMenuOffer.sampleDataReason)
        } else {
            self = .available
        }
    }

    /// Só o comando disponível abre o relatório.
    public var canOpen: Bool { self == .available }
}
