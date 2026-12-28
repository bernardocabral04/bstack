import Foundation

/// O transporte dos dados fictícios: no lugar dos pedidos HTTP, um ficheiro que
/// traz, por pool, a resposta que a API de gestão daria.
///
/// O ficheiro é um objeto JSON com uma entrada por pool, pelo `id`
/// (`personal`, `work`, `studio`). Cada entrada tem:
///
/// - `status`: o estado HTTP da resposta; sem ele, 200;
/// - `headers`: os cabeçalhos da resposta; sem eles, nenhum;
/// - `body`: o corpo. Um valor JSON vai como JSON; um texto vai tal como está,
///   para as respostas que não são JSON.
///
/// Um pool que não vem no ficheiro não responde, e um ficheiro que não se
/// consegue ler deixa os pools sem resposta: a ligação foi recusada.
///
/// O ficheiro é lido a cada pedido: trocar o seu conteúdo com a app a correr
/// muda o que a consulta seguinte traz. Nada se escreve em disco.
///
/// As horas escrevem-se em relação à hora da leitura, para o ficheiro mostrar o
/// mesmo estado em qualquer dia: `{{iso-30m}}` é a hora de há 30 minutos, como a
/// API a escreve («2026-12-16T11:30:00Z»), e `{{epoch+3d}}` é a de daqui a três
/// dias, em segundos, como os cabeçalhos do provider a escrevem. O sinal é
/// obrigatório, o número tem até seis algarismos e a unidade é `s`, `m`, `h` ou `d`. Uma hora escrita por inteiro
/// fica como está.
public struct FixtureTransport: ManagementTransport {
    private let file: URL
    private let now: @Sendable () -> Date

    /// - Parameters:
    ///   - file: o ficheiro de dados fictícios.
    ///   - now: a hora da leitura, a que as horas do ficheiro se referem.
    public init(file: URL, now: @escaping @Sendable () -> Date) {
        self.file = file
        self.now = now
    }

    public func send(_ request: ManagementRequest) async throws(TransportFailure) -> ManagementResponse {
        guard
            let text = try? String(contentsOf: file, encoding: .utf8),
            let answers = try? JSONSerialization.jsonObject(
                with: Data(Self.resolvingTimes(in: text, at: now()).utf8)) as? [String: Any],
            let answer = answers[request.pool.id] as? [String: Any],
            let response = Self.response(from: answer)
        else {
            throw .noConnection
        }
        return response
    }

    /// A resposta que a entrada de um pool descreve; `nil` quando um campo não
    /// tem a forma que devia, e então esse pool fica sem resposta.
    private static func response(from answer: [String: Any]) -> ManagementResponse? {
        var status = 200
        if let given = answer["status"] {
            // Um booleano não é um estado HTTP, embora o JSON o deixe ler como número.
            guard let number = given as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID(),
                let code = given as? Int
            else { return nil }
            status = code
        }
        var headers: [String: String] = [:]
        if let given = answer["headers"] {
            guard let fields = given as? [String: String] else { return nil }
            headers = fields
        }
        let body: Data
        switch answer["body"] {
        case nil:
            body = Data()
        case let text as String:
            body = Data(text.utf8)
        case let value?:
            guard let data = try? JSONSerialization.data(withJSONObject: value, options: .fragmentsAllowed) else {
                return nil
            }
            body = data
        }
        return ManagementResponse(status: status, headers: headers, body: body)
    }

    // MARK: - As horas

    /// Troca cada hora relativa pela hora que ela dá à hora da leitura.
    static func resolvingTimes(in text: String, at now: Date) -> String {
        text.replacing(#/\{\{(iso|epoch)([+-])([0-9]{1,6})([smhd])\}\}/#) { match in
            let unit: TimeInterval =
                switch match.4 {
                case "s": 1
                case "m": 60
                case "h": 3600
                default: 86400
                }
            let offset = (Double(match.3) ?? 0) * unit * (match.2 == "-" ? -1 : 1)
            let date = now.addingTimeInterval(offset)
            return match.1 == "iso"
                ? date.formatted(.iso8601)
                : String(Int(date.timeIntervalSince1970.rounded()))
        }
    }
}
