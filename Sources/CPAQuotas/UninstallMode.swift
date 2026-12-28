import CPAQuotasKit
import Foundation

/// O modo da desinstalação (`--withdraw-notifications`): retira do Notification
/// Center os avisos que a app lá deixou e sai. Sem a app ninguém os retira quando
/// a situação acaba, e só a própria app o pode fazer (ADR 0015).
///
/// É o script de instalação que o corre, a partir da app instalada, depois de a
/// fechar e antes de a retirar. Não abre a interface, não pede a autorização,
/// não lê nem escreve nada em disco e não fala com nenhum pool. Sai com 0 quando
/// o Notification Center fica sem avisos da app; com 1 quando algum ficou, e a
/// desinstalação diz então que ficaram e que se fecham à mão.
enum UninstallMode {
    /// Quantas vezes se confere, depois de pedir a retirada, que os avisos saíram.
    static let attempts = 15
    /// A pausa entre duas conferências: o macOS retira-os pouco depois do pedido.
    static let pause: Duration = .milliseconds(200)
    /// Quanto tempo o modo espera, no máximo, por o macOS responder.
    static let deadline: Duration = .seconds(10)

    /// Retira os avisos e termina o processo. Chama-se antes de a interface arrancar.
    static func run() -> Never {
        // O adaptador real só se cria aqui.
        let delivery = SystemNotificationCenter()
        Task.detached {
            let withdrawn = await withdrawAll(from: delivery, pause: { try? await Task.sleep(for: pause) })
            exit(withdrawn ? 0 : 1)
        }
        // Um macOS que não responde não deixa a desinstalação à espera: os
        // avisos contam como ficando.
        Task.detached {
            try? await Task.sleep(for: deadline)
            exit(1)
        }
        // A linha principal fica à espera: quem termina o processo é a retirada.
        while true { sleep(.max) }
    }

    /// Retira todos os avisos da app que estão no Notification Center, os de
    /// dados fictícios incluídos, e espera que o macOS os tire de lá.
    /// - Parameter pause: a espera entre duas conferências.
    /// - Returns: `false` quando algum aviso ficou no Notification Center.
    static func withdrawAll(
        from delivery: some NotificationDelivery, pause: () async -> Void
    ) async -> Bool {
        var delivered = await delivery.deliveredIdentifiers()
        guard !delivered.isEmpty else { return true }
        await delivery.withdraw(identifiers: delivered)
        for _ in 0..<attempts {
            delivered = await delivery.deliveredIdentifiers()
            if delivered.isEmpty { return true }
            await pause()
        }
        return false
    }
}
