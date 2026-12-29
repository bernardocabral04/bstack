import Foundation

/// Uma rota da API de gestão que uma ação com efeito usa. São estas e mais
/// nenhuma, todas sob `/v8/management`: a app não tem caminho para reiniciar um
/// serviço, criar, apagar ou descarregar contas, nem escrever a configuração.
public enum ActionRoute: CaseIterable, Hashable, Sendable {
    /// Desativar ou reativar: `name` e `disabled`.
    case credentialStatus
    /// A prioridade: `name` e `priority`, e mais nada.
    case credentialFields
    /// O endereço do início de sessão, apontado a uma conta.
    case oauthAuthURL
    /// A entrega do retorno do browser.
    case oauthCallback
    /// O estado do início de sessão.
    case oauthStatus
    /// O abandono do início de sessão.
    case oauthSession

    /// A rota escreve `disabled` ou `priority` numa conta: só o caminho comum a usa.
    public var writesCredentials: Bool {
        switch self {
        case .credentialStatus, .credentialFields: true
        case .oauthAuthURL, .oauthCallback, .oauthStatus, .oauthSession: false
        }
    }

    public var method: ManagementRequest.Method {
        switch self {
        case .credentialStatus, .credentialFields: .patch
        case .oauthAuthURL, .oauthStatus: .get
        case .oauthCallback: .post
        case .oauthSession: .delete
        }
    }

    public var path: String {
        switch self {
        case .credentialStatus: "/v8/management/credentials/status"
        case .credentialFields: "/v8/management/credentials/fields"
        case .oauthAuthURL: "/v8/management/oauth/auth-url"
        case .oauthCallback: "/v8/management/oauth/callback"
        case .oauthStatus: "/v8/management/oauth/status"
        case .oauthSession: "/v8/management/oauth/session"
        }
    }
}

/// O que um pedido de uma ação deu.
public enum ActionAnswer: Sendable {
    /// O pool respondeu, com o que for.
    case answered(ManagementResponse)
    /// Sem resposta dentro do corte. Num pedido de escrita o resultado é
    /// desconhecido: só uma nova leitura diz se foi aplicado.
    case noAnswer
    /// O pool está sem acesso: falta a chave de gestão, o pool rejeitou-a ou
    /// bloqueou o Mac. Nenhum outro pedido lhe é enviado enquanto assim estiver.
    case noAccess(NoAccessReason)
    /// O pedido não foi enviado: o corpo não se consegue escrever em JSON, ou é
    /// uma escrita numa conta pedida por fora do caminho comum.
    case notSent
}

/// Os pedidos das ações com efeito. Saem pelo leitor da loja de estado, e por
/// isso com a chave de gestão guardada, o corte dos 5 s e as mesmas retenções
/// das leituras: um pool que rejeitou a chave ou bloqueou o Mac não recebe mais
/// nenhum pedido, de leitura ou de escrita. Nunca repete um pedido por sua conta.
struct ActionRequests: Sendable {
    private let reader: ManagementReader
    private let clock: any StoreClock

    init(reader: ManagementReader, clock: any StoreClock) {
        self.reader = reader
        self.clock = clock
    }

    /// Envia um pedido de uma ação a um pool.
    /// - Parameters:
    ///   - query: os parâmetros do endereço.
    ///   - fields: os campos do corpo, em JSON; `nil` num pedido sem corpo.
    func send(
        _ route: ActionRoute,
        to pool: Pool,
        query: [URLQueryItem] = [],
        fields: [String: any Sendable]? = nil
    ) async -> ActionAnswer {
        var body: Data?
        if let fields {
            // Um corpo que não se consegue escrever não se envia a meio.
            guard JSONSerialization.isValidJSONObject(fields),
                let data = try? JSONSerialization.data(withJSONObject: fields, options: [.sortedKeys])
            else { return .notSent }
            body = data
        }
        let answer = await reader.send(
            to: pool, method: route.method, path: route.path, query: query,
            contentType: body == nil ? nil : "application/json", body: body, at: clock.now)
        switch answer {
        case .answered(let response): return .answered(response)
        case .noAnswer: return .noAnswer
        case .noAccess(let reason): return .noAccess(reason)
        }
    }

    /// O que uma escrita deu.
    enum WriteAnswer: Hashable, Sendable {
        /// O pool aceitou-a.
        case accepted
        /// O pool recusou-a: não foi aplicada.
        case refused
        /// O pool está sem acesso: não foi aplicada, e nenhum outro pedido de
        /// escrita se lhe envia.
        case noAccess
        /// Sem resposta: não se sabe se chegou ao serviço, nem se ainda o fará.
        case noAnswer
        /// Aceite só em parte: o primeiro campo foi aceite, e o seguinte não.
        case partial

        /// Sabe-se que a escrita não foi aplicada.
        var wasNotApplied: Bool {
            switch self {
            case .refused, .noAccess: true
            case .accepted, .noAnswer, .partial: false
            }
        }
    }

    /// Escreve numa conta os campos pedidos: `disabled` em `credentials/status`
    /// e `priority` em `credentials/fields`, cada um com o `name` e mais nada.
    /// Para na primeira escrita que o pool não aceita.
    func write(_ change: RequestedChange, to pool: Pool) async -> WriteAnswer {
        let name = change.credentialName.value
        var wrote = false
        if let disabled = change.disabled {
            let answer = await write(.credentialStatus, ["name": name, "disabled": disabled], to: pool)
            guard answer == .accepted else { return answer }
            wrote = true
        }
        if let priority = change.priority {
            let answer = await write(.credentialFields, ["name": name, "priority": priority], to: pool)
            // Com o primeiro campo já escrito, a conta ficou alterada em parte.
            guard answer == .accepted else { return wrote && answer != .noAnswer ? .partial : answer }
        }
        return .accepted
    }

    private func write(_ route: ActionRoute, _ fields: [String: any Sendable], to pool: Pool) async -> WriteAnswer {
        switch await send(route, to: pool, fields: fields) {
        case .answered(let response): (200...299).contains(response.status) ? .accepted : .refused
        case .noAnswer: .noAnswer
        case .noAccess: .noAccess
        case .notSent: .refused
        }
    }
}
