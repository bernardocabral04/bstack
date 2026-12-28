import SwiftUI

/// Uma conta no painel: a sua linha, as notas das pausas por modelo e, por baixo,
/// uma linha por janela, da mais curta para a mais longa, pela ordem que as
/// regras dão.
///
/// Uma conta que não pode servir não mostra números: o estado fica no lugar
/// deles, e um clique na linha abre as suas últimas medições.
struct AccountSection: View {
    let account: ShownAccount
    /// A hora a que o painel se mostra.
    let now: Date
    /// O lugar da primeira janela da conta na cascata de abertura.
    let cascade: CascadeLine

    @State private var showsLastReadings = false

    @Environment(\.locale) private var locale
    @Environment(\.timeZone) private var timeZone

    var body: some View {
        VStack(spacing: 0) {
            AccountRow(
                account: account,
                lastReadingsOpen: hasLastReadings ? showsLastReadings : nil,
                onToggleLastReadings: { showsLastReadings.toggle() }
            )
            ForEach(Array(pauseNotes.enumerated()), id: \.offset) { _, note in
                ModelPauseNote(note: note)
            }
            if canServe {
                windowRows(.reading)
            } else if showsLastReadings {
                windowRows(.lastReading)
            }
        }
    }

    private func windowRows(_ kind: WindowRow.Kind) -> some View {
        ForEach(Array(account.windows.enumerated()), id: \.element.window.name) { place, window in
            WindowRow(
                window: window, kind: kind, now: now,
                cascade: kind == .reading ? cascade.advanced(by: place) : nil)
        }
    }

    /// As notas das pausas por modelo que ainda decorrem.
    private var pauseNotes: [ValueLabel] {
        AccountWording.pauseNotes(
            account.account.modelPauses, at: now, in: RegionSettings(locale: locale, timeZone: timeZone))
    }

    private var canServe: Bool { account.account.state.canServe }

    /// As últimas medições: as janelas de uma conta que não pode servir.
    private var hasLastReadings: Bool { !canServe && !account.windows.isEmpty }
}
