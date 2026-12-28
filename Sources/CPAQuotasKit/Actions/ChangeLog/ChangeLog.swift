import Foundation

/// A costura do registo de alterações: o que a app guarda de cada ação com
/// efeito, para repor o estado anterior e reconhecer uma ação interrompida.
///
/// O condutor regista a intenção antes do primeiro pedido de escrita e o
/// desfecho no fim. O adaptador real é o ficheiro da pasta da app
/// (`ChangeLogFile`); os testes do condutor trocam-no por um falso.
///
/// Só corre uma ação com efeito de cada vez, e é ela que escreve no registo: o
/// registo conta com um só escritor, e não se defende de dois ao mesmo tempo.
public protocol ChangeLog: Sendable {
    /// Junta uma ação ao registo. Sem desfecho é a intenção: regista-se antes do
    /// primeiro pedido de escrita. Uma reautenticação regista-se uma só vez, no
    /// fim, já com o desfecho.
    func record(_ entry: ChangeLogEntry) throws

    /// Fecha a ação com o seu desfecho.
    /// - Throws: `ChangeLogError.unknownEntry` se o registo não tem essa ação.
    func recordOutcome(_ outcome: ChangeLogOutcome, of id: ChangeLogEntry.ID) throws

    /// As ações registadas, da mais antiga para a mais recente.
    func entries() throws -> [ChangeLogEntry]
}

public enum ChangeLogError: Error, Hashable, Sendable {
    /// O registo não tem a ação a que o desfecho pertence.
    case unknownEntry
    /// O registo que está em disco não se consegue ler. Não é um registo vazio:
    /// pode esconder uma ação interrompida.
    case unreadable
}
