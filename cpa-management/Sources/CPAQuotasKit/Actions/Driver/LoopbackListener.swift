import Foundation

/// A costura da escuta em localhost: o retorno do início de sessão.
///
/// Numa reautenticação o provider manda o browser de volta a uma porta fixa
/// deste Mac. O adaptador real escuta nela, só em `127.0.0.1` e só enquanto o
/// fluxo dura; os testes trocam-no por um falso. Só o ponto de entrada cria o
/// adaptador real.
public protocol LoopbackListener: Sendable {
    /// Começa a escutar na porta dada, só em `127.0.0.1`.
    /// - Throws: `LoopbackListenerFailure.portInUse` quando outra aplicação já
    ///   tem a porta.
    func listen(on port: Int) async throws(LoopbackListenerFailure) -> any LoopbackReturn
}

/// Uma escuta em curso: dura enquanto o fluxo durar.
public protocol LoopbackReturn: Sendable {
    /// O endereço completo com que o browser voltou. `nil` quando a escuta foi
    /// parada antes de ele voltar.
    func next() async -> URL?

    /// Para de escutar e liberta a porta.
    func stop() async
}

public enum LoopbackListenerFailure: Error, Hashable, Sendable {
    /// A porta de retorno está ocupada: o browser não consegue voltar aqui.
    case portInUse
}
