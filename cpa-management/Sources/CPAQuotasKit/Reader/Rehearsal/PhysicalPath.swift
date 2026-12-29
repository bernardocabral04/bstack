import Foundation

/// Um caminho tal como o disco o lê: a parte que existe, sem atalhos, e os nomes
/// que ainda faltam criar.
///
/// Resolve um nome de cada vez, como o sistema o faz ao abrir o caminho: um
/// atalho troca-se pelo seu destino, mesmo pendente, e um «..» sobe a partir da
/// pasta onde o caminho já chegou no disco, e não do texto. É este caminho que o
/// ensaio usa, e por isso é este que se confere.
///
/// Não há caminho quando o disco não o deixa ler até ao fim: mais atalhos
/// seguidos do que o sistema segue (um ciclo, ou uma cadeia longa), um nome que
/// não se consegue ler por outra razão que não faltar, ou um atalho que não se
/// consegue ler. O sistema também não chegava lá: quem confere recusa.
struct PhysicalPath {
    /// A pasta mais funda do caminho que existe, sem atalhos.
    let existing: String
    /// Os nomes que ainda não existem, por baixo dela, sem `.` nem `..`.
    let rest: [String]

    /// O maior número de atalhos seguidos, o mesmo do sistema (`MAXSYMLINKS`):
    /// como ele, desiste de um ciclo.
    private static let maximumLinks = 32

    init?(_ url: URL) {
        self.init(path: url.path)
    }

    /// - Parameter path: um caminho completo, tal como foi escrito: os `..`
    ///   ainda por resolver no disco.
    init?(path: String) {
        var pending = Array(path.split(separator: "/", omittingEmptySubsequences: true).map(String.init).reversed())
        var current = "/"
        var rest: [String] = []
        var links = 0
        while let name = pending.popLast() {
            if name == "." { continue }
            if name == ".." {
                // Numa parte que ainda não existe, «..» desfaz o nome anterior,
                // como fará quando ela for criada.
                if rest.isEmpty { current = Self.parent(of: current) } else { rest.removeLast() }
                continue
            }
            guard rest.isEmpty else {
                rest.append(name)
                continue
            }
            let candidate = current == "/" ? "/\(name)" : "\(current)/\(name)"
            var status = stat()
            guard lstat(candidate, &status) == 0 else {
                // Só um nome que falta fica por criar; outra falha não se lê.
                guard errno == ENOENT else { return nil }
                rest.append(name)
                continue
            }
            if status.st_mode & S_IFMT == S_IFLNK {
                guard links < Self.maximumLinks,
                    let target = try? FileManager.default.destinationOfSymbolicLink(atPath: candidate)
                else { return nil }
                links += 1
                if target.hasPrefix("/") { current = "/" }
                pending += target.split(separator: "/", omittingEmptySubsequences: true).map(String.init).reversed()
                continue
            }
            current = candidate
        }
        existing = current
        self.rest = rest
    }

    /// O caminho inteiro: o que existe e o que falta criar.
    var url: URL {
        var url = URL(filePath: existing, directoryHint: .isDirectory)
        for name in rest { url = url.appending(path: name, directoryHint: .isDirectory) }
        return url
    }

    /// A identidade de uma pasta no disco: o dispositivo e o inode. Dois caminhos
    /// para a mesma pasta (um atalho do sistema como `/System/Volumes/Data`,
    /// outras maiúsculas) dão a mesma.
    static func identity(of path: String) -> FileIdentity? {
        var status = stat()
        guard stat(path, &status) == 0 else { return nil }
        return FileIdentity(device: UInt64(status.st_dev), inode: UInt64(status.st_ino))
    }

    /// As pastas por cima de `existing`, a começar nela e a acabar em `/`, cada
    /// uma com os nomes que, a partir dela, levam ao caminho inteiro.
    var ancestors: [(path: String, below: [String])] {
        var result: [(String, [String])] = []
        var path = existing
        var below = rest
        while true {
            result.append((path, below))
            guard path != "/" else { break }
            below.insert((path as NSString).lastPathComponent, at: 0)
            path = Self.parent(of: path)
        }
        return result
    }

    /// A pasta de cima de um caminho sem atalhos.
    private static func parent(of path: String) -> String {
        let parent = (path as NSString).deletingLastPathComponent
        return parent.isEmpty ? "/" : parent
    }
}

/// A identidade de um ficheiro no disco.
struct FileIdentity: Hashable {
    let device: UInt64
    let inode: UInt64
}
