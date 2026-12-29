import Foundation

/// Confere uma resposta aceite com o contrato: o cabeçalho `X-CPA-VERSION`,
/// `files` e, em cada conta Claude ou Codex, os campos que a app lê, pelos nomes
/// e pelos tipos. Regista só nomes e tipos, nunca um valor.
///
/// Quem diz o que é uma conta que se lê é o descodificador da listagem: no fim, a
/// resposta passa por ele, e uma conta que ele não leia falha o contrato mesmo
/// que nenhum campo tenha parecido errado aqui.
enum ListingContract {
    static func check(_ response: ManagementResponse, from pool: Pool, at now: Date) -> PoolContractCheck {
        var findings = Findings()
        let versionIsKnown = checkVersion(in: response.headers, into: &findings)
        checkBody(response.body, into: &findings)

        if findings.mismatches.isEmpty {
            switch ListingDecoder.decode(body: response.body, headers: response.headers, pool: pool, now: now) {
            case .unknownAnswer:
                findings.mismatch("files", expected: "a listing the app reads", found: "another form")
            case .listing(let listing) where listing.unreadableAccountCount > 0:
                findings.mismatch("files[]", expected: "accounts the app reads", found: "an account it cannot read")
            case .listing:
                break
            }
        }

        let outcome: PoolContractCheck.Outcome =
            if !findings.mismatches.isEmpty {
                .fails(findings.mismatches)
            } else if versionIsKnown {
                .conforms
            } else {
                .unknownVersion
            }
        return PoolContractCheck(pool: pool, outcome: outcome, fields: findings.fields)
    }

    // MARK: - A versão

    /// - Returns: se o pool disse uma versão que a app sabe ler.
    private static func checkVersion(in headers: [String: String], into findings: inout Findings) -> Bool {
        let field = ListingDecoder.versionHeader
        guard let text = headers.first(where: { $0.key.lowercased() == field.lowercased() })?.value else {
            findings.note(field, "absent")
            return false
        }
        guard let version = CPAVersion(text) else {
            findings.note(field, "string that is not a version")
            return false
        }
        findings.note(field, "version")
        if version < .minimumReadable {
            findings.mismatch(field, expected: "\(CPAVersion.minimumReadable) or later", found: "an older version")
        }
        return true
    }

    // MARK: - O corpo

    private static func checkBody(_ body: Data, into findings: inout Findings) {
        guard let json = try? JSONSerialization.jsonObject(with: body, options: .fragmentsAllowed) else {
            findings.mismatch("body", expected: "object", found: "not JSON")
            return
        }
        guard let top = json as? [String: Any] else {
            findings.mismatch("body", expected: "object", found: JSONType.name(of: json))
            return
        }
        guard findings.expect("files", top["files"], .array), let files = top["files"] as? [Any] else { return }
        for entry in files {
            guard let account = entry as? [String: Any] else {
                findings.mismatch("files[]", expected: "object", found: JSONType.name(of: entry))
                continue
            }
            // O provider lê-se primeiro: uma conta de outro provider ignora-se sem
            // se olhar para o resto.
            guard findings.expect("files[].provider", account["provider"], .string),
                let name = account["provider"] as? String,
                let provider = Provider.allCases.first(where: { $0.name.lowercased() == name.lowercased() })
            else { continue }
            checkAccount(account, of: provider, into: &findings)
        }
    }

    private static func checkAccount(_ account: [String: Any], of provider: Provider, into findings: inout Findings) {
        let path = "files[]."
        findings.expect(path + "id", account["id"], .string)
        findings.expect(path + "name", account["name"], .nonEmptyString)
        findings.expect(path + "email", account["email"], .address)
        findings.expect(path + "status", account["status"], .string)
        findings.expect(path + "disabled", account["disabled"], .boolean)
        findings.expect(path + "unavailable", account["unavailable"], .boolean)
        findings.expect(path + "requires_sign_in", account["requires_sign_in"], .boolean)
        findings.expect(path + "renewal_state", account["renewal_state"], .string)
        findings.expect(path + "access_token_expires_at", account["access_token_expires_at"], .timestamp, optional: true)
        findings.expect(path + "priority", account["priority"], .integer, optional: true)

        if findings.expect(path + "cooldowns", account["cooldowns"], .array),
            let cooldowns = account["cooldowns"] as? [Any]
        {
            for cooldown in cooldowns { checkCooldown(cooldown, into: &findings) }
        }
        if findings.expect(path + "quota", account["quota"], .object), let quota = account["quota"] as? [String: Any] {
            checkQuota(quota, at: path + "quota", of: provider, into: &findings)
        }
        if findings.expect(path + "model_quotas", account["model_quotas"], .object, optional: true),
            let models = account["model_quotas"] as? [String: Any]
        {
            // O nome de um modelo é um valor: não se regista.
            for (_, quota) in models.sorted(by: { $0.key < $1.key }) {
                guard findings.expect(path + "model_quotas{}", quota, .object), let quota = quota as? [String: Any]
                else { continue }
                checkQuota(quota, at: path + "model_quotas{}", of: provider, into: &findings)
            }
        }
    }

    private static func checkCooldown(_ cooldown: Any, into findings: inout Findings) {
        let path = "files[].cooldowns[]"
        guard findings.expect(path, cooldown, .object), let cooldown = cooldown as? [String: Any] else { return }
        // `model_key` só é do contrato no âmbito de modelo.
        if findings.expect(path + ".scope", cooldown["scope"], .string), cooldown["scope"] as? String == "model" {
            findings.expect(path + ".model_key", cooldown["model_key"], .string)
        }
        findings.expect(path + ".http_status", cooldown["http_status"], .integer, optional: true)
        findings.expect(path + ".retry_at", cooldown["retry_at"], .timestamp)
    }

    private static func checkQuota(
        _ quota: [String: Any], at path: String, of provider: Provider, into findings: inout Findings
    ) {
        let observed = findings.expect(path + ".observed_at", quota["observed_at"], .timestamp, optional: true)
        guard findings.expect(path + ".signals", quota["signals"], .object),
            let signals = quota["signals"] as? [String: Any]
        else { return }
        var headers: [String: String] = [:]
        for (name, value) in signals.sorted(by: { $0.key < $1.key }) {
            guard let value = value as? String else {
                findings.mismatch(path + ".signals{}", expected: "string", found: JSONType.name(of: value))
                continue
            }
            headers[name.lowercased()] = value
        }
        // Sem hora de observação o leitor não tira janelas do grupo: os seus
        // cabeçalhos não são lidos, e por isso não se conferem.
        guard observed, quota["observed_at"] is String else { return }
        WindowSignals.check(headers, at: path + ".signals", of: provider, into: &findings)
    }
}

// MARK: - Os cabeçalhos do provider

/// Os cabeçalhos de onde saem as janelas, na forma em que o leitor os lê. Um
/// cabeçalho noutra forma não dá erro na app: a sua janela fica sem medição. É
/// por isso que a verificação o confere.
private enum WindowSignals {
    /// Os cabeçalhos de uma janela: o que diz que ela existe, e os que a completam.
    private struct Family {
        let prefix: String
        /// O sufixo do cabeçalho que diz que a janela existe: um número.
        let usage: String
        /// Os sufixos dos outros cabeçalhos da janela: números inteiros.
        let integers: [String]
        /// As janelas que a app conhece. Nessas, os outros cabeçalhos têm de vir.
        let known: Set<String>
        /// O sufixo do cabeçalho com os minutos da janela, quando o provider o dá.
        /// Uma janela de 0 minutos não é janela: o leitor ignora-a, e os seus
        /// outros cabeçalhos podem faltar.
        var length: String? = nil
    }

    private static let claude = Family(
        prefix: "anthropic-ratelimit-unified-", usage: "-utilization", integers: ["-reset"],
        known: ["5h", "7d", "7d_oi"])
    private static let codex = Family(
        prefix: "x-codex-", usage: "-used-percent", integers: ["-reset-at", "-window-minutes"],
        known: ["primary", "secondary"], length: "-window-minutes")

    /// - Parameter headers: os cabeçalhos de um grupo, pelo nome em minúsculas.
    static func check(_ headers: [String: String], at path: String, of provider: Provider, into findings: inout Findings) {
        let family =
            switch provider {
            case .claude: claude
            case .codex: codex
            }
        for name in headers.keys.sorted() {
            guard name.hasPrefix(family.prefix), name.hasSuffix(family.usage),
                name.count > family.prefix.count + family.usage.count
            else { continue }
            let window = String(name.dropFirst(family.prefix.count).dropLast(family.usage.count))
            // O nome de uma janela que a app não conhece é texto do pool: não se imprime.
            let shown = family.known.contains(window) ? window : "<other>"
            if let length = family.length, headers[family.prefix + window + length].flatMap({ Int($0) }) == 0 {
                // Como no leitor: os outros cabeçalhos da janela já não se conferem.
                findings.note("\(path)[\(family.prefix)\(shown)\(length)]", "integer")
                findings.note("\(path)[\(family.prefix)\(shown)]", "ignored window (0 minutes)")
                continue
            }
            let usage = headers[name].flatMap(Double.init).map(\.isFinite) ?? false
            findings.record(
                "\(path)[\(family.prefix)\(shown)\(family.usage)]", expected: "number",
                found: usage ? nil : "string that is not a number")
            for suffix in family.integers {
                let companion = family.prefix + window + suffix
                let field = "\(path)[\(family.prefix)\(shown)\(suffix)]"
                switch headers[companion] {
                case let value? where Int(value) != nil:
                    findings.note(field, "integer")
                case .some:
                    findings.record(field, expected: "integer", found: "string that is not an integer")
                case nil where family.known.contains(window):
                    findings.record(field, expected: "integer", found: "absent")
                case nil:
                    break
                }
            }
        }
    }
}

// MARK: - O que se encontrou

/// Os tipos do contrato.
private enum ContractType: String {
    case string
    case nonEmptyString = "non-empty string"
    /// Um texto com a forma de um endereço.
    case address
    /// Uma hora como a API de gestão a escreve: RFC 3339, com ou sem frações de segundo.
    case timestamp
    case boolean
    case integer
    case array
    case object
}

/// Os nomes e os tipos que a verificação encontrou num pool, e o que não confere.
private struct Findings {
    private var order: [String] = []
    private var types: [String: Set<String>] = [:]
    private(set) var mismatches: [ContractMismatch] = []

    /// Os campos pela ordem em que apareceram, cada um com os seus tipos por ordem alfabética.
    var fields: [ContractField] {
        order.map { ContractField(name: $0, types: types[$0, default: []].sorted()) }
    }

    mutating func note(_ field: String, _ type: String) {
        if types[field] == nil { order.append(field) }
        types[field, default: []].insert(type)
    }

    /// Um campo que não confere. O mesmo desvio em várias contas diz-se uma vez.
    mutating func mismatch(_ field: String, expected: String, found: String) {
        let mismatch = ContractMismatch(field: field, expected: expected, found: found)
        if !mismatches.contains(mismatch) { mismatches.append(mismatch) }
    }

    /// Regista um campo com o tipo esperado ou, quando `found` vem, com o desvio.
    mutating func record(_ field: String, expected: String, found: String?) {
        note(field, found ?? expected)
        if let found { mismatch(field, expected: expected, found: found) }
    }

    /// Confere um campo com o seu tipo e regista o que veio.
    /// - Parameter optional: o campo pode faltar, ou vir a `null`.
    /// - Returns: se o campo confere.
    @discardableResult
    mutating func expect(_ field: String, _ value: Any?, _ type: ContractType, optional: Bool = false) -> Bool {
        let json = JSONType.name(of: value)
        if optional, value == nil || value is NSNull {
            note(field, json)
            return true
        }
        let found: String? =
            switch type {
            case .string: value is String ? nil : json
            case .nonEmptyString:
                switch value as? String {
                case ""?: "empty string"
                case .some: nil
                case nil: json
                }
            case .address:
                switch (value as? String).map(Address.init) {
                case .some(.some): nil
                case .some(nil): "string that is not an address"
                case nil: json
                }
            case .timestamp:
                switch (value as? String).map(Self.isTimestamp) {
                case true?: nil
                case false?: "string that is not a timestamp"
                case nil: json
                }
            case .boolean, .integer, .array, .object: json == type.rawValue ? nil : json
            }
        record(field, expected: type.rawValue, found: found)
        return found == nil
    }

    private static func isTimestamp(_ text: String) -> Bool {
        (try? Date.ISO8601FormatStyle(includingFractionalSeconds: false).parse(text)) != nil
            || (try? Date.ISO8601FormatStyle(includingFractionalSeconds: true).parse(text)) != nil
    }
}

/// O tipo JSON de um valor, pelo nome. Nunca o valor.
private enum JSONType {
    static func name(of value: Any?) -> String {
        switch value {
        case nil: "absent"
        case is NSNull: "null"
        case let number as NSNumber where CFGetTypeID(number) == CFBooleanGetTypeID(): "boolean"
        case let number as NSNumber: Int(exactly: number.doubleValue) == nil ? "number" : "integer"
        case is String: "string"
        case is [Any]: "array"
        case is [String: Any]: "object"
        default: "unknown"
        }
    }
}
