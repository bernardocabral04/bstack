import Foundation
import Testing

@testable import CPAQuotasKit

// O texto da confirmação de desativar e de reativar, em cada caso, tal como o
// ADR 0012 o escreve. Cada confirmação sai da leitura do gesto, pelo falso da
// API de gestão.

private typealias C = DisableBench

@MainActor
@Suite("A confirmação de desativar e de reativar")
struct DisableConfirmationTests {
    @Test("Desativar diz que contas continuam ativas, com a quota restante, para onde passam as sessões e que os outros pools não são afetados")
    func disableSaysTheTargetAndTheImpact() async throws {
        let bench = DisableBench()

        let shown = try await bench.confirmation(.disable, on: "walter@example.com", in: .work).content

        #expect(shown.command == .disable)
        #expect(shown.title == "Disable Claude · w…@example.com in Work?")
        #expect(
            shown.impact
                == "Claude · d…@example.org stays active (41%). Sessions in progress move to it. Personal and Studio are not affected."
        )
        #expect(shown.warning == nil)
        #expect(shown.unreadPools == nil)
        #expect(shown.confirmTitle == "Disable")
        #expect(shown.isDestructive)
    }

    @Test("Com mais de uma conta ativa, diz cada uma pela ordem do painel, e as sessões passam para elas")
    func disableWithTwoAccountsThatStayActive() async throws {
        let bench = DisableBench([
            .personal: [C.credential("ana@example.com")],
            .work: [
                C.credential("walter@example.com", left: 80),
                C.credential("dora@example.org", left: 41, priority: 1),
                C.credential("bea@example.org", left: 12, priority: 3),
            ],
            .studio: [C.credential("kim@example.org")],
        ])

        let shown = try await bench.confirmation(.disable, on: "walter@example.com", in: .work).content

        #expect(
            shown.impact
                == "Claude · b…@example.org stays active (12%). Claude · d…@example.org stays active (41%). Sessions in progress move to them. Personal and Studio are not affected."
        )
    }

    @Test("Numa conta partilhada, diz que os pools onde a conta também existe não são afetados")
    func sharedAccount() async throws {
        let bench = DisableBench([
            .personal: [C.credential("walter@example.com", left: 80)],
            .work: [C.credential("walter@example.com", left: 80), C.credential("dora@example.org", left: 41)],
            .studio: [C.credential("walter@example.com", left: 80)],
        ])

        let shown = try await bench.confirmation(.disable, on: "walter@example.com", in: .work).content

        #expect(
            shown.impact
                == "Claude · d…@example.org stays active (41%). Sessions in progress move to it. Personal and Studio, where this account also exists, are not affected."
        )
    }

    @Test("Numa conta partilhada com um só dos outros pools, diz qual é")
    func accountSharedWithOnePool() async throws {
        let bench = DisableBench([
            .personal: [C.credential("ana@example.com")],
            .work: [C.credential("walter@example.com", left: 80), C.credential("dora@example.org", left: 41)],
            .studio: [C.credential("walter@example.com", left: 80)],
        ])

        let shown = try await bench.confirmation(.disable, on: "walter@example.com", in: .work).content

        #expect(
            shown.impact
                == "Claude · d…@example.org stays active (41%). Sessions in progress move to it. Studio, where this account also exists, and Personal are not affected."
        )
    }

    @Test("Diz quando outra conta do provider não pode servir, e uma conta desativada não entra")
    func anotherAccountCannotServe() async throws {
        let bench = DisableBench([
            .personal: [C.credential("ana@example.com")],
            .work: [
                C.credential("walter@example.com", left: 80, priority: 3),
                C.credential("dora@example.org", left: 41, priority: 2),
                C.credential("rui@example.org", tokenExpired: true),
                C.credential("lia@example.org", disabled: true),
            ],
            .studio: [C.credential("kim@example.org")],
        ])

        let shown = try await bench.confirmation(.disable, on: "walter@example.com", in: .work).content

        #expect(
            shown.impact
                == "Claude · d…@example.org stays active (41%). Sessions in progress move to it. Claude · r…@example.org cannot serve (Token expired). Personal and Studio are not affected."
        )
        #expect(shown.warning == nil)
    }

    @Test("Uma conta com o `name` repetido no pool conta uma só vez")
    func aRepeatedNameCountsOnce() async throws {
        let bench = DisableBench([
            .personal: [C.credential("ana@example.com")],
            .work: [
                C.credential("walter@example.com", left: 80),
                C.credential("dora@example.org", left: 41),
                C.credential("dora@example.org", left: 41),
            ],
            .studio: [C.credential("kim@example.org")],
        ])

        let shown = try await bench.confirmation(.disable, on: "walter@example.com", in: .work).content

        #expect(
            shown.impact
                == "Claude · d…@example.org stays active (41%). Sessions in progress move to it. Personal and Studio are not affected."
        )
    }

    @Test("Quando nenhuma conta desse provider pode servir depois da ação, mostra o aviso destacado, e desativar continua permitido")
    func noAccountWillBeAbleToServe() async throws {
        let bench = DisableBench([
            .personal: [C.credential("ana@example.com")],
            .work: [
                C.credential("walter@example.com", left: 80),
                C.credential("carla@example.com", provider: "codex"),
                C.credential("rui@example.org", provider: "codex", tokenExpired: true),
            ],
            .studio: [C.credential("kim@example.org")],
        ])

        let confirmation = try await bench.confirmation(.disable, on: "carla@example.com", in: .work)

        #expect(confirmation.content.title == "Disable Codex · c…@example.com in Work?")
        #expect(
            confirmation.content.impact
                == "Codex · r…@example.org cannot serve (Token expired). Personal and Studio are not affected.")
        #expect(
            confirmation.content.warning
                == "No Codex account will be able to serve in Work. Codex requests to Work will fail.")
        confirmation.confirm()
        #expect(try await bench.result().mark == .done)
        #expect(bench.api.credential("carla@example.com", in: .work)?.disabled == true)
    }

    @Test("O aviso destacado aparece também quando o provider não tem outra conta no pool")
    func theOnlyAccountOfTheProvider() async throws {
        let bench = DisableBench()

        let shown = try await bench.confirmation(.disable, on: "ana@example.com", in: .personal).content

        #expect(shown.impact == "Work and Studio are not affected.")
        #expect(shown.warning == "No Claude account will be able to serve in Personal. Claude requests to Personal will fail.")
    }

    @Test("Uma conta de estado desconhecido conta como conta que não pode servir, e não trava a ação")
    func unknownStateCannotServe() async throws {
        let bench = DisableBench(
            [
                .personal: [C.credential("ana@example.com")],
                .work: [C.credential("walter@example.com", left: 80), C.credential("dora@example.org", left: 41)],
                .studio: [C.credential("kim@example.org")],
            ], unknownState: ["dora@example.org"])

        let shown = try await bench.confirmation(.disable, on: "walter@example.com", in: .work).content

        #expect(
            shown.impact
                == "Claude · d…@example.org cannot serve (Unknown state). Personal and Studio are not affected.")
        #expect(shown.warning == "No Claude account will be able to serve in Work. Claude requests to Work will fail.")
    }

    @Test("Uma conta ativa sem medição na janela geral de 7 dias continua ativa, sem número")
    func anActiveAccountWithoutAReading() async throws {
        let bench = DisableBench([
            .personal: [C.credential("ana@example.com")],
            .work: [C.credential("walter@example.com", left: 80), C.credential("dora@example.org")],
            .studio: [C.credential("kim@example.org")],
        ])

        let shown = try await bench.confirmation(.disable, on: "walter@example.com", in: .work).content

        #expect(
            shown.impact
                == "Claude · d…@example.org stays active (No reading). Sessions in progress move to it. Personal and Studio are not affected."
        )
    }

    @Test("Com um outro pool por ler, a confirmação di-lo e a ação continua disponível")
    func anotherPoolNotRead() async throws {
        let bench = DisableBench()
        bench.api.setUnreachable(.studio)

        let shown = try await bench.confirmation(.disable, on: "walter@example.com", in: .work).content

        #expect(shown.unreadPools == "Studio was not read. The list of other pools with this account may be incomplete.")
        #expect(shown.impact.hasSuffix("Personal and Studio are not affected."))
    }

    @Test("Reativar é curto: o alvo, que o pool volta a encaminhar pedidos para a conta, «Cancel» e «Enable»")
    func enableIsShort() async throws {
        let bench = DisableBench()

        let shown = try await bench.confirmation(.enable, on: "kim@example.org", in: .studio).content

        #expect(shown.command == .enable)
        #expect(shown.title == "Enable Claude · k…@example.org in Studio?")
        #expect(shown.impact == "Studio starts routing Claude requests to it again.")
        #expect(shown.warning == nil)
        #expect(shown.confirmTitle == "Enable")
        #expect(!shown.isDestructive)
    }
}
