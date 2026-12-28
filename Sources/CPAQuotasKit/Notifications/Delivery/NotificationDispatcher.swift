import Foundation

/// A marca dos avisos que a app entrega.
public enum NotificationMarking: Hashable, Sendable {
    /// Os avisos verdadeiros: o identificador é o hash da situação.
    case real
    /// Os avisos de dados fictícios: levam o subtítulo «Sample data» e um
    /// identificador próprio, que nunca é o de um aviso verdadeiro.
    case sampleData

    /// O que abre o identificador de um aviso de dados fictícios. Um hash é
    /// hexadecimal: nenhum aviso verdadeiro começa assim.
    private static let samplePrefix = "sample-data-"

    func identifier(of situation: SituationHash) -> String {
        switch self {
        case .real: situation.hex
        case .sampleData: Self.samplePrefix + situation.hex
        }
    }

    /// O aviso com este identificador é desta marca.
    func owns(_ identifier: String) -> Bool {
        identifier.hasPrefix(Self.samplePrefix) == (self == .sampleData)
    }

    /// A situação de um aviso desta marca, pelo seu identificador.
    func situation(of identifier: String) -> SituationHash {
        switch self {
        case .real: SituationHash(hex: identifier)
        case .sampleData: SituationHash(hex: String(identifier.dropFirst(Self.samplePrefix.count)))
        }
    }

    var subtitle: String? {
        switch self {
        case .real: nil
        case .sampleData: NotificationWording.sampleData
        }
    }
}

/// O despacho dos avisos: a cada consulta corre as regras dos avisos, grava a
/// memória e só depois retira e envia o que elas devolvem, por quem entrega.
///
/// A memória grava-se antes de cada envio: uma falha a meio perde um aviso e
/// nunca o repete. Um aviso que o macOS recusa, como faz com a autorização
/// recusada, fica dado por entregue: ligar os avisos mais tarde não traz os antigos.
@MainActor
public final class NotificationDispatcher {
    /// O que o macOS disse da autorização da última vez que a app perguntou.
    /// `nil` antes de arrancar.
    public private(set) var authorization: NotificationAuthorization?

    /// Chamado quando a autorização muda, e da primeira vez que se sabe: é por
    /// aqui que o rodapé fica a saber que os avisos estão desligados.
    public var onAuthorizationChange: (@MainActor (NotificationAuthorization) -> Void)?

    /// Chamado quando a memória não se consegue gravar. O que a app diz disso é
    /// de quem a monta.
    public var onMemoryNotSaved: (@MainActor () -> Void)?

    private let delivery: any NotificationDelivery
    private let memoryFile: SituationMemoryFile?
    private let marking: NotificationMarking
    private let region: @MainActor () -> RegionSettings

    /// O que a app já avisou. `nil` é a falta de memória.
    private var memory: SituationMemory?

    /// O que está à espera de vez: o arranque e as consultas tratam-se um de
    /// cada vez, pela ordem em que chegam.
    private var waiting: [@MainActor () async -> Void] = []
    private var isWorking = false

    /// - Parameters:
    ///   - delivery: quem envia e retira os avisos.
    ///   - memoryFile: o ficheiro da memória dos avisos. `nil` com dados
    ///     fictícios: a memória fica só em memória, cada arranque começa sem
    ///     ela e a app não escreve nada em disco.
    ///   - marking: a marca dos avisos.
    ///   - region: as definições de região do Mac, para as horas dos avisos.
    public init(
        delivery: any NotificationDelivery,
        memoryFile: SituationMemoryFile?,
        marking: NotificationMarking,
        region: @escaping @MainActor () -> RegionSettings
    ) {
        self.delivery = delivery
        self.memoryFile = memoryFile
        self.marking = marking
        self.region = region
        memory = memoryFile?.load()
    }

    // MARK: - Em fila, a seguir a loja

    /// O arranque, sem esperar por ele. A retirada do que um arranque anterior
    /// deixou entra na fila, antes de qualquer consulta que acabe depois. O
    /// pedido de autorização fica fora dela: pode ficar no ecrã sem resposta, e
    /// as consultas tratam-se na mesma, com a memória a avançar. Só a leitura
    /// da resposta volta à fila, para nunca se cruzar com a de uma consulta.
    public func launch() {
        enqueue { await self.withdrawLeftovers() }
        Task {
            await self.requestAuthorizationIfUndecided()
            self.enqueue { await self.readAuthorization() }
        }
    }

    /// Passa a seguir a loja de estado: cada consulta que acaba, as leituras dos
    /// pools de uma ação com efeito incluídas, trata-se pela ordem em que acabou.
    public func follow(_ store: StateStore) {
        // A loja fica com o despacho: quem a tem não precisa de o guardar.
        store.onRefreshFinished = { finished in
            self.enqueue {
                await self.handle(finished.refresh, at: finished.at, unreachableSince: finished.unreachableSince)
            }
        }
    }

    private func enqueue(_ work: @escaping @MainActor () async -> Void) {
        waiting.append(work)
        guard !isWorking else { return }
        isWorking = true
        Task {
            while !waiting.isEmpty { await waiting.removeFirst()() }
            isWorking = false
        }
    }

    // MARK: - O arranque e cada consulta

    /// O mesmo arranque, passo a passo e à espera da resposta ao pedido de
    /// autorização. A app arranca por `launch()`, que não espera por ela.
    func start() async {
        await withdrawLeftovers()
        await requestAuthorizationIfUndecided()
        await readAuthorization()
    }

    /// Pede a autorização se o macOS ainda não a decidiu, e nunca insiste: com
    /// ela já dada ou recusada, não pede.
    private func requestAuthorizationIfUndecided() async {
        if await delivery.authorization() == .notDetermined {
            _ = await delivery.requestAuthorization()
        }
    }

    /// Sem ficheiro de memória, retira os avisos desta marca que um arranque
    /// anterior deixou: a memória que os retirava foi-se com ele.
    private func withdrawLeftovers() async {
        guard memoryFile == nil else { return }
        let leftover = await delivery.deliveredIdentifiers().filter(marking.owns)
        if !leftover.isEmpty { await delivery.withdraw(identifiers: leftover) }
    }

    /// Uma consulta acabou: corre as regras e entrega e retira o que elas devolvem.
    /// - Parameters:
    ///   - now: a hora da consulta.
    ///   - unreachableSince: a hora da primeira consulta a que cada pool deixou
    ///     de responder.
    public func handle(_ refresh: Refresh, at now: Date, unreachableSince: [Pool: Date]) async {
        let outcome = SituationRules.apply(memory: memory, refresh: refresh, at: now)
        // A primeira consulta bem-sucedida sem memória: o ponto de partida.
        let isStartingPoint = memory == nil && outcome.memory != nil
        if outcome.memory != memory {
            do {
                if let memoryFile, let next = outcome.memory { try memoryFile.save(next) }
                memory = outcome.memory
            } catch {
                // Sem a memória em disco nada se envia nem se retira: a app fica
                // como se esta consulta não tivesse acontecido, e a seguinte
                // tenta outra vez. Assim nenhum aviso se repete depois de reiniciar.
                onMemoryNotSaved?()
                await readAuthorization()
                return
            }
        }
        var withdrawn = outcome.withdraw.map(marking.identifier)
        if isStartingPoint { withdrawn += await orphans(after: refresh) }
        if !withdrawn.isEmpty { await delivery.withdraw(identifiers: withdrawn) }
        let region = region()
        for situation in outcome.send {
            let text = NotificationWording.text(of: situation, at: now, in: region, unreachableSince: unreachableSince)
            let notification = AppNotification(
                identifier: marking.identifier(of: situation.id), title: text.title, body: text.body,
                subtitle: marking.subtitle, playsDefaultSound: text.playsDefaultSound)
            // Um envio que falha não se repete: a memória já o deu por entregue.
            try? await delivery.deliver(notification)
        }
        await readAuthorization()
    }

    /// Os avisos desta marca que estão no Notification Center, que a memória
    /// não dá por entregues e que são de um pool que a consulta leu por inteiro.
    /// No ponto de partida são os de situações que acabaram enquanto a memória
    /// esteve perdida: sem isto ninguém os retirava. O aviso de uma situação
    /// que continua fica, e a memória nova retira-o quando ela acabar; o de um
    /// pool que não foi lido por inteiro também fica, porque não se sabe se a
    /// situação acabou. The notice of a pool that is no longer configured goes.
    private func orphans(after refresh: Refresh) async -> [String] {
        let held = Set((memory?.entries ?? [:]).filter(\.value.mark.isDelivered).keys.map(marking.identifier))
        let readPools = Pool.allCases.filter { if case .read = refresh.reads[$0] { true } else { false } }
        return await delivery.deliveredIdentifiers().filter { identifier in
            guard marking.owns(identifier), !held.contains(identifier) else { return false }
            let situation = marking.situation(of: identifier)
            return readPools.contains(where: situation.isOf) || situation.pool == nil
        }
    }

    /// Pergunta ao macOS pela autorização, que o utilizador pode mudar nas
    /// Definições com a app a correr, e avisa quem a mostra se mudou.
    private func readAuthorization() async {
        let current = await delivery.authorization()
        guard current != authorization else { return }
        authorization = current
        onAuthorizationChange?(current)
    }
}
