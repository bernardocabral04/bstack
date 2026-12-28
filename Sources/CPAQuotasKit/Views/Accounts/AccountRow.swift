import SwiftUI

/// A linha de uma conta: o provider e o endereço mascarado e, à direita, o que a
/// conta diz de si quando não mostra janelas: o estado de uma conta que não pode
/// servir, com o seu símbolo, ou «No reading». Uma conta não tem número principal.
///
/// A marca de conta partilhada fica ao lado do endereço e passa para a linha de
/// baixo quando não cabe. Uma conta desativada fica toda em texto secundário.
///
/// No fim da linha há um lugar reservado para o botão do menu da conta, e o
/// estado acaba antes dele. O clique direito na linha abre o mesmo menu. Os dois
/// gestos convivem: a linha abre as últimas medições, o botão e o clique direito
/// agem.
struct AccountRow: View {
    let account: ShownAccount
    /// Se as últimas medições estão abertas. `nil` quando a linha não abre nada:
    /// a conta pode servir, ou não tem últimas medições.
    let lastReadingsOpen: Bool?
    /// Abre e fecha as últimas medições.
    let onToggleLastReadings: () -> Void

    @Environment(\.accountActions) private var accountActions
    @State private var isHovered = false

    var body: some View {
        row
            // O botão fica por cima da linha, no seu lugar: o clique nele não
            // abre as últimas medições.
            .overlay(alignment: .topTrailing) {
                AccountMenuButton(account: account.account, isRowHovered: isHovered)
                    .padding(.trailing, Measure.panelSideMargin)
            }
            .onHover { isHovered = $0 }
            .accountContextMenu(for: account.account, actions: accountActions)
    }

    @ViewBuilder private var row: some View {
        if lastReadingsOpen == nil {
            lines
        } else {
            // O único gesto do painel que abre conteúdo: o clique na linha.
            Button(action: onToggleLastReadings) {
                lines.contentShape(Rectangle())
            }
            .buttonStyle(.plain)
        }
    }

    @ViewBuilder private var lines: some View {
        if account.sharedWith.isEmpty {
            line(withMark: false)
        } else {
            ViewThatFits(in: .horizontal) {
                line(withMark: true)
                VStack(spacing: 0) {
                    line(withMark: false)
                    sharedMark
                        .indentedUnderAccount()
                        .frame(maxWidth: .infinity, minHeight: Measure.rowHeight, alignment: .leading)
                }
            }
        }
    }

    private func line(withMark: Bool) -> some View {
        HStack(spacing: Measure.Spacing.pt6) {
            if let lastReadingsOpen {
                // A seta diz sozinha que a linha abre as últimas medições: lê-se.
                Symbol.lastReadings.spokenImage
                    .rotationEffect(lastReadingsOpen ? Measure.LastReadingsArrow.openRotation : .zero)
            }
            Text(AccountWording.title(of: account.account))
                .font((isDisabled ? TypeRole.accountDisabled : .account).font)
                .foregroundStyle(textColor)
            if withMark {
                sharedMark
            }
            Spacer(minLength: 0)
            // O estado lê-se sempre inteiro: é o endereço que cede quando não cabem os dois.
            trailing
                .fixedSize()
                .layoutPriority(1)
        }
        .lineLimit(1)
        // O estado acaba antes do lugar do botão do menu da conta.
        .padding(.trailing, AccountMenuButton.placeWidth)
        .padding(.horizontal, Measure.panelSideMargin)
        .frame(height: Measure.rowHeight)
        .highlightsChange(
            of: ShownByRefresh(
                state: account.account.state, hasNoReading: account.windows.isEmpty, sharedWith: account.sharedWith))
        .accessibilityElement(children: .combine)
    }

    /// O que a linha mostra da consulta: o estado da conta, «No reading» e a
    /// marca de conta partilhada.
    private struct ShownByRefresh: Equatable {
        let state: AccountState
        let hasNoReading: Bool
        let sharedWith: [Pool]
    }

    /// O elo e «shared with …», em texto secundário.
    private var sharedMark: some View {
        HStack(spacing: Measure.Spacing.pt4) {
            Symbol.sharedAccount.image
                .foregroundStyle(Symbol.sharedAccount.colorRole.color)
                .accessibilityHidden(true)
            Text(AccountWording.sharedMark(with: account.sharedWith))
                .font(TypeRole.detail.font)
                .foregroundStyle(ColorRole.secondaryText.color)
        }
        .lineLimit(1)
    }

    /// O estado no lugar dos números, ou «No reading» numa conta que pode servir
    /// e não tem janelas com medição.
    @ViewBuilder private var trailing: some View {
        if let state = AccountWording.stateLabel(of: account.account.state) {
            HStack(spacing: Measure.Spacing.pt4) {
                state.symbol.image
                    .foregroundStyle(state.symbol.colorRole.color)
                    .accessibilityHidden(true)
                Text(state.text)
                    .font(TypeRole.detail.font)
                    .foregroundStyle(textColor)
            }
        } else if account.windows.isEmpty {
            Text(AccountWording.noReading)
                .font(TypeRole.detail.font)
                .foregroundStyle(ColorRole.primaryText.color)
        }
    }

    private var isDisabled: Bool { account.account.state == .disabled }

    private var textColor: Color {
        (isDisabled ? ColorRole.secondaryText : .primaryText).color
    }
}
