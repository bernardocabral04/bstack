import Foundation

/// Um início de sessão apontado a uma conta, do pedido do endereço à
/// verificação (ADR 0007, 0009 e 0012).
///
/// Pede ao pool o endereço do início de sessão apontado à conta, e só abre o
/// browser se o pool confirmar o alvo (`target_auth_id` igual ao `id` da
/// conta); se não, cancela a sessão. Escuta o retorno na porta fixa do
/// provider, só em `127.0.0.1` e só enquanto o fluxo dura, confere o `state` e
/// entrega o endereço completo ao pool. Consulta o estado no máximo 5 minutos.
/// Abandonar cancela a sessão no pool. No fim volta a ler os pools e
/// regista só o desfecho, nunca uma intenção.
@MainActor
struct ReauthenticationFlow {
    /// O tempo que o serviço espera por um início de sessão.
    static let signInWindow = 300
    /// De quantos em quantos segundos se pergunta ao pool pelo estado.
    static let statusInterval = 2

    let run: ActionRun
    let browser: any BrowserOpener

    func perform() async -> ActionEnd {
        let account = run.account
        // Sem confirmação além do gesto; mas se, na leitura do gesto, a conta já
        // não é uma conta a reautenticar, a ação não começa.
        guard run.isStillOffered else { return .result(ReauthenticateWording.nothingToReauthenticate(account)) }

        let (events, sink) = AsyncStream.makeStream(of: ReauthenticationEvent.self)
        defer { sink.finish() }
        let model = ReauthenticateModel(account: account, gestures: sink)
        run.show(model)

        // O endereço do início de sessão, apontado à conta. Os 5 minutos do
        // serviço contam desde que ele o recebe: os da app contam desde antes,
        // para o tempo dela acabar primeiro.
        let deadline = run.clock.now.addingTimeInterval(TimeInterval(Self.signInWindow))
        let session: SignInSession
        let request = await requestSignIn(for: account)
        if model.isCancelled {
            // «Cancel» enquanto o pool respondia: a janela fecha, seja qual for a resposta.
            if let state = request.state { await cancelSession(state) }
            return finish(.cancelled, nil)
        }
        switch request {
        case .failed(let state):
            if let state { await cancelSession(state) }
            return finish(.failed, ReauthenticateWording.failed(account))
        case .notConfirmed(let state):
            // A versão sozinha nunca abre o browser: sem o alvo confirmado, a
            // sessão cancela-se antes de ele abrir.
            if let state { await cancelSession(state) }
            return finish(.notConfirmed, ReauthenticateWording.notConfirmed(account))
        case .confirmed(let confirmed):
            session = confirmed
        }

        // A escuta do retorno, antes de o browser abrir. Com a porta ocupada, o
        // utilizador cola o endereço.
        let port = account.provider.signInReturnPort
        var listening: (any LoopbackReturn)?
        if let listener = run.listener {
            listening = try? await listener.listen(on: port)
        } else {
            await cancelSession(session.state)
            return finish(.failed, ReauthenticateWording.failed(account))
        }
        if model.isCancelled {
            await listening?.stop()
            await cancelSession(session.state)
            return finish(.cancelled, nil)
        }
        guard browser.open(session.url) else {
            await listening?.stop()
            await cancelSession(session.state)
            return finish(.failed, ReauthenticateWording.failed(account))
        }
        model.browserOpened(
            secondsLeft: Self.secondsLeft(until: deadline, at: run.clock.now), occupiedPort: listening == nil ? port : nil,
            isReturn: { session.isReturn($0) })

        let returns = listening.map { listening in
            Task {
                while let url = await listening.next() { sink.yield(.returned(url)) }
            }
        }
        let clock = run.clock
        let ticks = Task {
            while (try? await clock.sleep(for: 1)) != nil { sink.yield(.tick) }
        }
        let outcome = await wait(for: session, events: events, until: deadline, model: model)
        ticks.cancel()
        returns?.cancel()
        await listening?.stop()

        switch outcome {
        case .cancelled:
            await cancelSession(session.state)
            return finish(.cancelled, nil)
        case .timedOut:
            await cancelSession(session.state)
            return finish(.timedOut, ReauthenticateWording.timedOut)
        case .failed(let sessionIsOver):
            if !sessionIsOver { await cancelSession(session.state) }
            return finish(.failed, ReauthenticateWording.failed(account))
        case .wrongAccount:
            // É o serviço que recusa, sem gravar nada. «Nothing changed» só
            // depois de voltar a ler o pool.
            model.verifying()
            let comparison = await run.verify()
            return finish(.identityRefused, ReauthenticateWording.wrongAccount(account, target: comparison.target))
        case .signedIn:
            model.verifying()
            let comparison = await run.verify()
            return finish(.done, reauthenticated(account, comparison))
        }
    }

    // MARK: - A espera

    private enum WaitOutcome {
        case signedIn
        case wrongAccount
        case cancelled
        case timedOut
        /// - Parameter sessionIsOver: o pool já terminou a sessão: não há o
        ///   que cancelar.
        case failed(sessionIsOver: Bool)
    }

    private func wait(
        for session: SignInSession, events: AsyncStream<ReauthenticationEvent>, until deadline: Date,
        model: ReauthenticateModel
    ) async -> WaitOutcome {
        var delivered = false
        var tickCount = 0
        for await event in events {
            switch event {
            case .cancel:
                return .cancelled
            case .returned(let url):
                // Um retorno de outra sessão não se entrega.
                guard !delivered, session.isReturn(url) else { continue }
                switch await deliver(url) {
                case .refused:
                    return .failed(sessionIsOver: false)
                case .unknown:
                    // Sem resposta, não se sabe se chegou: nunca se reenvia às
                    // cegas, e é o estado que o diz.
                    delivered = true
                case .accepted:
                    delivered = true
                    if let outcome = await status(of: session) { return outcome }
                }
            case .tick:
                tickCount += 1
                let secondsLeft = Self.secondsLeft(until: deadline, at: run.clock.now)
                model.update(secondsLeft: secondsLeft)
                if secondsLeft <= 0 {
                    // Uma última pergunta: o início de sessão pode ter chegado no último segundo.
                    return await status(of: session) ?? .timedOut
                }
                if tickCount % Self.statusInterval == 0, let outcome = await status(of: session) { return outcome }
            }
        }
        return .cancelled
    }

    // MARK: - Os pedidos do início de sessão

    private enum SignInRequest {
        case confirmed(SignInSession)
        /// O pool abriu a sessão sem confirmar a conta.
        case notConfirmed(state: String?)
        /// O pedido falhou, ou a resposta não se consegue usar. Traz o `state`
        /// de uma sessão que o pool abriu, para a cancelar.
        case failed(state: String?)

        /// O `state` de uma sessão que o pool abriu.
        var state: String? {
            switch self {
            case .confirmed(let session): session.state
            case .notConfirmed(let state), .failed(let state): state
            }
        }
    }

    /// `GET /v8/management/oauth/auth-url`, com o provider e o `name` da conta.
    private func requestSignIn(for account: Account) async -> SignInRequest {
        let answer = await run.send(
            .oauthAuthURL,
            query: [
                URLQueryItem(name: "provider", value: account.provider.managementName),
                URLQueryItem(name: "name", value: account.credentialName.value),
            ])
        guard case .answered(let response) = answer, (200...299).contains(response.status),
            let fields = Self.fields(of: response)
        else { return .failed(state: nil) }
        let state = (fields["state"] as? String).flatMap { $0.isEmpty ? nil : $0 }
        guard fields["target_auth_id"] as? String == account.id.value else { return .notConfirmed(state: state) }
        // Só um endereço web se abre no browser.
        guard let state, let address = fields["url"] as? String, let url = URL(string: address),
            ["https", "http"].contains(url.scheme?.lowercased())
        else { return .failed(state: state) }
        return .confirmed(SignInSession(url: url, state: state))
    }

    private enum Delivery {
        case accepted
        case refused
        /// Sem resposta: não se sabe se o pool o recebeu.
        case unknown
    }

    /// `POST /v8/management/oauth/callback`, com o endereço completo do retorno.
    private func deliver(_ url: URL) async -> Delivery {
        let answer = await run.send(
            .oauthCallback,
            fields: ["provider": run.account.provider.managementName, "redirect_url": url.absoluteString])
        switch answer {
        case .answered(let response): return (200...299).contains(response.status) ? .accepted : .refused
        case .noAnswer: return .unknown
        case .noAccess, .notSent: return .refused
        }
    }

    /// `GET /v8/management/oauth/status`. `nil` enquanto o pool ainda espera.
    private func status(of session: SignInSession) async -> WaitOutcome? {
        switch await run.send(.oauthStatus, query: [URLQueryItem(name: "state", value: session.state)]) {
        case .noAnswer:
            // Uma pergunta sem resposta não acaba a espera: a seguinte pode ter.
            return nil
        case .noAccess, .notSent:
            return .failed(sessionIsOver: false)
        case .answered(let response):
            guard (200...299).contains(response.status), let fields = Self.fields(of: response) else {
                // O pool já não conhece a sessão.
                return .failed(sessionIsOver: true)
            }
            switch fields["status"] as? String {
            case "ok": return .signedIn
            case "error":
                let error = (fields["error"] as? String ?? "").lowercased()
                return error.contains("does not match target credential") ? .wrongAccount : .failed(sessionIsOver: true)
            default: return nil
            }
        }
    }

    /// `DELETE /v8/management/oauth/session`: o pool abandona a sessão.
    private func cancelSession(_ state: String) async {
        _ = await run.send(.oauthSession, query: [URLQueryItem(name: "state", value: state)])
    }

    private static func fields(of response: ManagementResponse) -> [String: Any]? {
        try? JSONSerialization.jsonObject(with: response.body) as? [String: Any]
    }

    // MARK: - O fim

    /// Regista o desfecho, e só ele, e devolve como a ação acaba. Sem
    /// resultado, a janela fecha: o utilizador desistiu.
    private func finish(_ outcome: ChangeLogOutcome.Result, _ result: ActionResult?) -> ActionEnd {
        let account = run.account
        let now = run.clock.now
        // O registo de uma reautenticação não protege nenhuma reposição: se não
        // ficar escrito, o desfecho na janela não muda.
        try? run.changeLog.record(
            ChangeLogEntry(
                id: UUID(), time: now, pool: account.pool, provider: account.provider, action: .reauthenticate,
                accounts: [ChangeLogAccount(account, after: ChangeLogFields())],
                outcome: ChangeLogOutcome(outcome, at: now)))
        return result.map(ActionEnd.result) ?? .closed
    }

    /// O resultado de um início de sessão que o pool aceitou, pelo que a
    /// releitura dos pools mostrou.
    private func reauthenticated(_ account: Account, _ comparison: PoolsComparison) -> ActionResult {
        let otherPools = ActionWording.otherPools(
            ChangeOutcome(
                kind: .done, unchangedPools: comparison.unchangedPools, changedPools: comparison.changedPools,
                unverifiedPools: Pool.allCases.filter {
                    comparison.notReadBefore.contains($0) || comparison.notReadAfter.contains($0)
                },
                lastReading: run.listing))
        // A conta como a releitura a deu: só uma credencial dela conta.
        let credentials = run.listing.accounts.filter { $0.credentialName == account.credentialName }
        let lastState = comparison.target == .notRead || credentials.count != 1 ? nil : credentials[0].state
        return ReauthenticateWording.reauthenticated(account, comparison, lastState: lastState, otherPools: otherPools)
    }

    /// Os segundos que faltam até ao prazo, arredondados para cima.
    private static func secondsLeft(until deadline: Date, at now: Date) -> Int {
        Int(deadline.timeIntervalSince(now).rounded(.up))
    }
}

/// Uma sessão de início de sessão que o pool abriu, apontada à conta.
struct SignInSession: Sendable {
    /// O endereço a abrir no browser.
    let url: URL
    /// O `state` da sessão: o retorno do browser tem de o trazer.
    let state: String

    /// O endereço é o retorno desta sessão: traz o seu `state`.
    func isReturn(_ url: URL) -> Bool {
        URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems?
            .first { $0.name == "state" }?.value == state
    }
}

extension Provider {
    /// O nome do provider nos pedidos à API de gestão.
    var managementName: String {
        switch self {
        case .claude: "claude"
        case .codex: "codex"
        }
    }

    /// A porta fixa a que o provider devolve o browser depois do início de sessão.
    public var signInReturnPort: Int {
        switch self {
        case .claude: 54545
        case .codex: 1455
        }
    }
}
