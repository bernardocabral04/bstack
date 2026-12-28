import CPAQuotasKit
import Foundation

/// O modo de verificação do contrato (`--verify-contract`): lê os pools
/// reais com as chaves do Keychain, confere a versão e os nomes e os tipos dos
/// campos do contrato, imprime só nomes e tipos e sai com 0 ou 1. Não guarda
/// nada e não abre a interface.
enum VerifyContractMode {
    /// Corre a verificação e termina o processo. Chama-se antes de a interface arrancar.
    static func run() -> Never {
        // Os adaptadores reais só se criam aqui.
        let adapters = LiveAdapters(report: { problem in
            write("CPA Quotas: \(problem.message)", to: .standardError)
        })
        let transport = adapters.transport
        let keychain = adapters.keychain

        Task.detached {
            let report = await ContractCheck.run(transport: transport, keychain: keychain, at: .now)
            for line in report.lines { write(line, to: .standardOutput) }
            exit(report.exitCode)
        }
        // A linha principal fica à espera: quem termina o processo é a verificação.
        while true { sleep(.max) }
    }

    private static func write(_ line: String, to output: FileHandle) {
        output.write(Data("\(line)\n".utf8))
    }
}
