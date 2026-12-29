/// A máscara do endereço: a primeira letra e o domínio, como «a…@example.com».
/// É a única forma em que um endereço sai do leitor.
enum AddressMask {
    /// O sinal que fica no lugar das letras escondidas.
    static let ellipsis = "…"

    /// Mascara os endereços das contas de um provider, pela ordem dada. Quando dois
    /// endereços diferentes ficariam iguais, cada um mostra mais letras do início,
    /// só as que o distinguem dos outros.
    static func masks(for addresses: [Address]) -> [String] {
        // Colidem os endereços com a mesma primeira letra e o mesmo domínio.
        var groups: [String: Set<String>] = [:]
        for address in addresses {
            groups[mask(address, letters: 1).lowercased(), default: []].insert(address.local.lowercased())
        }
        return addresses.map { address in
            let local = address.local.lowercased()
            let others = (groups[mask(address, letters: 1).lowercased()] ?? []).subtracting([local])
            return mask(address, letters: lettersToTellApart(local, from: others))
        }
    }

    /// Quantas letras do início distinguem uma parte local das outras. Dois
    /// endereços iguais são a mesma identidade, e nenhuma letra os distingue: por
    /// isso as outras são sempre diferentes desta.
    private static func lettersToTellApart(_ local: String, from others: Set<String>) -> Int {
        let longest = max(local.count, others.map(\.count).max() ?? 1)
        return (1...longest).first { letters in
            others.allSatisfy { $0.prefix(letters) != local.prefix(letters) }
        } ?? longest
    }

    private static func mask(_ address: Address, letters: Int) -> String {
        "\(address.local.prefix(letters))\(ellipsis)@\(address.domain)"
    }
}
