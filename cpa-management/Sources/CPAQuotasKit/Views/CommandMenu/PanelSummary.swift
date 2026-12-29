import Foundation

extension RefreshState {
    /// O resumo: o texto de «Copy Summary». Texto simples e alinhado, que segue o
    /// painel linha a linha com as mesmas palavras: a hora da última atualização,
    /// cada pool com a versão do CLIProxyAPI que disse e o seu estado, cada
    /// provider com o total, cada conta com a marca ou o estado, e cada janela
    /// com a percentagem e a reposição ou a idade.
    ///
    /// Os estados vêm por palavras e sem símbolos: onde o painel mostra um
    /// símbolo sozinho, o resumo escreve as palavras desse símbolo. Uma conta só
    /// aparece pelo endereço mascarado.
    ///
    /// Vive com as vistas porque se escreve com as palavras do painel, que são
    /// delas; não lê o relógio, a rede nem o disco: recebe os dados e a hora.
    /// - Parameters:
    ///   - now: a hora a que o painel se mostra.
    ///   - region: as definições de região com que as horas se escrevem.
    ///   - isSampleData: a app corre com dados fictícios.
    public func summary(at now: Date, in region: RegionSettings, isSampleData: Bool) -> String {
        SummaryText(state: self, now: now, region: region, isSampleData: isSampleData).text
    }
}

/// O resumo a ser escrito: as palavras são as do painel, e só o alinhamento e a
/// linha do pool são seus.
private struct SummaryText {
    let state: RefreshState
    let now: Date
    let region: RegionSettings
    let isSampleData: Bool

    /// O recuo de cada nível, em espaços: o provider, a conta e a janela.
    private static let providerIndent = String(repeating: " ", count: 2)
    private static let accountIndent = String(repeating: " ", count: 4)
    private static let windowIndent = String(repeating: " ", count: 6)
    /// A largura mínima da coluna do nome da janela: cabe «7d · per model».
    private static let narrowestWindowName = 14
    /// A largura da coluna da percentagem: cabe «100%».
    private static let percentageWidth = 4
    /// O que separa as partes de uma linha, como no painel.
    private static let separator = " · "

    var text: String {
        // O que o painel mostra à mesma hora.
        let content = PanelContent(state: state, at: now)
        let nameWidth = Self.windowNameWidth(in: content.pools)
        var blocks = [heading(of: content).joined(separator: "\n")]
        blocks += content.pools.map { lines(of: $0, windowNameWidth: nameWidth).joined(separator: "\n") }
        return blocks.joined(separator: "\n\n")
    }

    // MARK: A cabeça

    /// O nome da app e a hora da última atualização, e por baixo o que o rodapé
    /// diz por cima de «Updated …»: os dados fictícios e a consulta falhada.
    private func heading(of content: PanelContent) -> [String] {
        let updated = content.updatedAt.map(dayAndClock) ?? RefreshWording.noData
        var lines = ["CPA Quotas" + Self.separator + updated]
        if isSampleData { lines.append(FooterWording.sampleData) }
        if let failed = content.failedRefresh {
            lines.append(RefreshWording.failed(failed, in: region).text)
        }
        return lines
    }

    /// O dia e a hora por inteiro, «Wed 16 Dec 17:58»: o resumo lê-se noutro dia,
    /// por isso leva sempre o dia.
    private func dayAndClock(_ date: Date) -> String {
        let style = Date.FormatStyle(locale: region.locale, calendar: region.calendar, timeZone: region.timeZone)
        return [
            date.formatted(style.weekday(.abbreviated)),
            date.formatted(style.day().month(.abbreviated)),
            CompactNumber.clock(date, in: region),
        ].joined(separator: " ")
    }

    // MARK: O pool

    private func lines(of pool: ShownPool, windowNameWidth: Int) -> [String] {
        var lines = [bandLine(of: pool)]
        if let remedy = PoolStateWording.remedy(of: pool, at: now, in: region) {
            lines.append(Self.providerIndent + remedy.text)
        }
        for provider in pool.providers {
            lines.append(totalLine(of: provider))
            for account in provider.accounts {
                lines += self.lines(of: account, windowNameWidth: windowNameWidth)
            }
        }
        return lines
    }

    /// A faixa do pool: o nome, a versão do CLIProxyAPI que o pool disse e o
    /// estado do pool inteiro. Um pool de versão desconhecida fica sem a versão.
    private func bandLine(of pool: ShownPool) -> String {
        var parts = [pool.pool.name]
        if let version = state.pools[pool.pool]?.lastReading?.version {
            parts.append("CLIProxyAPI \(version)")
        }
        if let bandState = PoolStateWording.bandState(of: pool, at: now, in: region) {
            parts.append(bandState.label.text)
        }
        return parts.joined(separator: Self.separator)
    }

    // MARK: O provider

    /// O provider e o total do pool, com as palavras dos símbolos que o painel
    /// lhe põe: o de nível e o da medição antiga.
    private func totalLine(of provider: ShownProvider) -> String {
        var parts = [provider.provider.name, provider.total.text]
        switch provider.total {
        case .noAccountCanServe:
            parts += [Symbol.criticalLevel.spokenText].compactMap(\.self)
        case .noReading:
            break
        case .sum(let sum):
            parts += [Self.words(of: sum.level), sum.containsOldReading ? Symbol.oldReading.spokenText : nil]
                .compactMap(\.self)
        }
        return Self.providerIndent + parts.joined(separator: Self.separator)
    }

    // MARK: A conta

    /// A conta pelo endereço mascarado, com a marca de conta partilhada e o
    /// estado ou «No reading»; por baixo, as pausas por modelo e as janelas. Uma
    /// conta que não pode servir mostra o estado no lugar dos números.
    private func lines(of account: ShownAccount, windowNameWidth: Int) -> [String] {
        var parts = [account.account.maskedAddress]
        if !account.sharedWith.isEmpty {
            parts.append(AccountWording.sharedMark(with: account.sharedWith))
        }
        if let state = AccountWording.stateLabel(of: account.account.state) {
            parts.append(state.text)
        } else if account.windows.isEmpty {
            parts.append(AccountWording.noReading)
        }
        var lines = [Self.accountIndent + parts.joined(separator: Self.separator)]
        lines += AccountWording.pauseNotes(account.account.modelPauses, at: now, in: region)
            .map { Self.windowIndent + $0.text }
        if account.account.state.canServe {
            lines += account.windows.map { line(of: $0, nameWidth: windowNameWidth) }
        }
        return lines
    }

    // MARK: A janela

    /// A janela: o nome, a percentagem alinhada à direita e a reposição ou a
    /// idade. Uma janela reposta sem leitura não tem número.
    private func line(of window: ShownWindow, nameWidth: Int) -> String {
        // Enche pelos caracteres que se veem: o nome nunca se corta.
        let fill = String(repeating: " ", count: max(nameWidth - window.label.count, 0))
        let name = Self.windowIndent + window.label + fill
        switch WindowLook(window, kind: .reading) {
        case .resetWithoutReading:
            return name + " " + WindowWording.resetWithoutReading(window.window.reset, at: now, in: region).text
        case .level(let level, let percent):
            let reset = WindowWording.reset(window.window.reset, at: now, in: region).shown.text
            let note = [reset, Self.words(of: level)].compactMap(\.self).joined(separator: Self.separator)
            return name + Self.column(percent) + note
        case .notCurrent(let percent, _, let note):
            switch note {
            case .age:
                return name + Self.column(percent) + WindowWording.age(of: window.window.reading, at: now).text
            case .clockMismatch:
                return name + Self.column(percent) + WindowWording.clockMismatch
            }
        }
    }

    /// A coluna da percentagem, alinhada à direita, com o que a separa do nome e
    /// da reposição.
    private static func column(_ percent: Double) -> String {
        let number = CompactNumber.percent(percent)
        let fill = String(repeating: " ", count: max(percentageWidth - number.count, 0))
        return " " + fill + number + "  "
    }

    /// A largura da coluna do nome da janela: a do nome mais comprido que o
    /// resumo escreve, para as percentagens ficarem todas na mesma coluna.
    private static func windowNameWidth(in pools: [ShownPool]) -> Int {
        let names = pools.flatMap(\.providers).flatMap(\.accounts)
            .filter(\.account.state.canServe)
            .flatMap(\.windows).map(\.label.count)
        return max(names.max() ?? 0, narrowestWindowName)
    }

    /// O nível por palavras, as do seu símbolo. Um nível normal não diz nada.
    private static func words(of level: QuotaLevel?) -> String? {
        switch level {
        case .attention: Symbol.attentionLevel.spokenText
        case .critical: Symbol.criticalLevel.spokenText
        case .normal, nil: nil
        }
    }
}
