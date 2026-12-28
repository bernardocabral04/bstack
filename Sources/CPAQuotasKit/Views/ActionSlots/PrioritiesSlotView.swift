import SwiftUI

/// O que a janela da ação mostra no lugar de mudar prioridades: a lista das
/// prioridades, que o lugar mostra por `ActionRun.show`.
struct PrioritiesSlotView: View {
    /// O que o ecrã do lugar guarda.
    let model: any ActionSlotModel

    var body: some View {
        if let list = model as? PrioritiesList {
            PrioritiesListView(list: list)
        }
    }
}
