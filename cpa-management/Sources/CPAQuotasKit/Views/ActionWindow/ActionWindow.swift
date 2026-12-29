import SwiftUI

/// A janela da ação: acompanha uma ação com efeito do princípio ao fim. Mostra,
/// por esta ordem, a leitura do pool, o ecrã da própria ação (a confirmação, nas
/// que a têm), os passos e o resultado, com o que foi verificado e o que não foi.
///
/// Só fecha por um gesto, e nunca enquanto a ação corre: nessas fases não tem
/// botões. Desenha o que o condutor diz e não sabe quem a aloja.
public struct ActionWindow: View {
    private let driver: ActionDriver

    public init(driver: ActionDriver) {
        self.driver = driver
    }

    public var body: some View {
        if let phase = driver.phase {
            ActionWindowPhase(
                phase: phase,
                onClose: { driver.close() },
                onReview: { driver.review() },
                onTryAgain: { driver.tryAgain() },
                onKeepAsIs: { driver.keepAsIs() },
                onRestore: { driver.restorePreviousState() })
        }
    }
}

/// Uma fase da janela da ação.
struct ActionWindowPhase: View {
    let phase: ActionPhase
    let onClose: () -> Void
    let onReview: () -> Void
    let onTryAgain: () -> Void
    /// Os dois gestos da ação interrompida.
    var onKeepAsIs: () -> Void = {}
    var onRestore: () -> Void = {}

    @Environment(\.locale) private var locale
    @Environment(\.timeZone) private var timeZone

    var body: some View {
        Group {
            switch phase {
            case .reading(let pool):
                ActionWindowLayout(title: ActionWording.reading(pool)) {
                    ProgressView().controlSize(.small)
                } buttons: {
                }
            case .slot(let command, let model):
                slot(for: command, model: model)
            case .steps(let steps):
                ActionWindowLayout(title: steps.title) {
                    ActionStepList(steps: steps.steps)
                } buttons: {
                }
            case .changed(let changed):
                ActionWindowLayout(title: ActionWording.changedTitle(of: changed)) {
                    ForEach(ActionWording.changes(changed), id: \.self) { Text($0) }
                    Text(ActionWording.changedClosing(of: changed))
                } buttons: {
                    ActionButton(role: .cancel, title: ActionWording.cancel, action: onClose)
                    ActionButton(title: ActionWording.review, action: onReview)
                }
            case .interrupted(let interrupted):
                InterruptedActionView(interrupted: interrupted, onKeepAsIs: onKeepAsIs, onRestore: onRestore)
            case .interruptedNotRead(let notRead):
                InterruptedActionNotReadView(
                    notRead: notRead, reason: InterruptedWording.body(of: notRead, noAccess: noAccessWording),
                    onDone: onClose)
            case .stopped(let stop):
                result(ActionWording.stopped(stop, noAccess: noAccessWording))
            case .result(let result):
                self.result(result)
            }
        }
        // Cada botão sabe pelo ambiente se é o predefinido desta fase.
        .environment(\.defaultActionButtonRole, ActionButtonRole.defaultRole(in: phase))
        // O Esc é o gesto de cancelar ou fechar; enquanto a ação corre não faz nada.
        .onExitCommand(perform: onClose)
    }

    private func result(_ result: ActionResult) -> some View {
        ActionWindowLayout(mark: result.mark, title: result.title) {
            Text(result.body)
        } buttons: {
            ActionButton(role: .done, title: ActionWording.done, action: onClose)
            if result.offersTryAgain {
                ActionButton(title: ActionWording.tryAgain, action: onTryAgain)
            }
        }
    }

    /// O ecrã do lugar da ação que conduz o comando.
    @ViewBuilder private func slot(for command: AccountCommand, model: any ActionSlotModel) -> some View {
        switch command {
        case .disable, .enable: DisableSlotView(model: model)
        case .changePriorities: PrioritiesSlotView(model: model)
        case .reauthenticate: ReauthenticateSlotView(model: model)
        }
    }

    /// O que a faixa de um pool sem acesso diz e o que resolve o problema, com
    /// as palavras do painel.
    private func noAccessWording(_ pool: Pool, _ reason: NoAccessReason) -> (title: String, remedy: String) {
        let region = RegionSettings(locale: locale, timeZone: timeZone)
        let shown = ShownPool(pool: pool, status: .noAccess(reason), level: .attention, lastReadAt: nil, providers: [])
        // A hora a que o painel se mostra só conta para dizer o dia de uma hora
        // que não é de hoje.
        let now = Date.now
        return (
            PoolStateWording.bandState(of: shown, at: now, in: region)?.label.text ?? "",
            PoolStateWording.remedy(of: shown, at: now, in: region)?.text ?? ""
        )
    }
}
