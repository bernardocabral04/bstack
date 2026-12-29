import AppKit
import Foundation

/// A abertura do browser: quem abre o endereço do início de sessão.
///
/// Não é uma costura dos ADR: é um adaptador real, que só o ponto de entrada
/// cria. Os testes trocam-no por um falso, e nenhum abre um browser.
public protocol BrowserOpener: Sendable {
    /// Abre o endereço no browser por omissão do Mac.
    /// - Returns: `false` quando o macOS não o conseguiu abrir.
    @MainActor func open(_ url: URL) -> Bool
}

/// O browser por omissão do Mac. Só o ponto de entrada o cria.
public struct SystemBrowserOpener: BrowserOpener {
    public init() {}

    @MainActor
    public func open(_ url: URL) -> Bool {
        NSWorkspace.shared.open(url)
    }
}
