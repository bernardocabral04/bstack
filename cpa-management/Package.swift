// swift-tools-version: 6.0

import PackageDescription

// Um só pacote, na raiz: a biblioteca de um só alvo e o executável fino.
// Sem projeto Xcode e sem dependências de terceiros.
let package = Package(
    name: "CPAQuotas",
    platforms: [.macOS("26.0")],
    targets: [
        // A biblioteca: uma pasta por parte, mais `Shared` para os tipos partilhados.
        .target(name: "CPAQuotasKit"),
        // O ponto de entrada: lê os argumentos de arranque e cria os adaptadores reais.
        .executableTarget(name: "CPAQuotas", dependencies: ["CPAQuotasKit"]),
        // As mesmas pastas da biblioteca, e `EntryPoint` para a leitura dos argumentos
        // de arranque; `Fixtures` entra como recurso, com a sua estrutura.
        .testTarget(
            name: "CPAQuotasKitTests",
            dependencies: ["CPAQuotasKit", "CPAQuotas"],
            resources: [.copy("Fixtures")]
        ),
    ],
    swiftLanguageModes: [.v6]
)
