/// A versão do CLIProxyAPI de um pool, lida do cabeçalho `X-CPA-VERSION`.
public struct CPAVersion: Hashable, Comparable, Sendable, CustomStringConvertible {
    public let major: Int
    public let minor: Int
    public let patch: Int

    public init(major: Int, minor: Int, patch: Int) {
        self.major = major
        self.minor = minor
        self.patch = patch
    }

    /// Lê uma versão escrita como «8.1.27», com ou sem «v» inicial. Qualquer outra
    /// forma é uma versão que a app não sabe ler, e devolve `nil`.
    public init?(_ text: String) {
        var text = Substring(text.trimmingWhitespace())
        if text.first == "v" || text.first == "V" { text = text.dropFirst() }
        let parts = text.split(separator: ".", omittingEmptySubsequences: false)
        guard parts.count == 3 else { return nil }
        var numbers: [Int] = []
        for part in parts {
            // Só algarismos ASCII: `Int("+27")` e os algarismos de outras escritas não contam.
            guard !part.isEmpty, part.utf8.allSatisfy({ (0x30...0x39).contains($0) }),
                let number = Int(part)
            else { return nil }
            numbers.append(number)
        }
        self.init(major: numbers[0], minor: numbers[1], patch: numbers[2])
    }

    public var description: String { "\(major).\(minor).\(patch)" }

    public static func < (left: CPAVersion, right: CPAVersion) -> Bool {
        (left.major, left.minor, left.patch) < (right.major, right.minor, right.patch)
    }
}

extension String {
    /// O texto sem os espaços e as mudanças de linha das pontas.
    fileprivate func trimmingWhitespace() -> String {
        var text = Substring(self)
        while let first = text.first, first.isWhitespace { text = text.dropFirst() }
        while let last = text.last, last.isWhitespace { text = text.dropLast() }
        return String(text)
    }
}
