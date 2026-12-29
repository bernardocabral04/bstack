import Foundation
import Testing

@testable import CPAQuotasKit

@Suite("O estado da conta, as pausas por modelo e a prioridade")
struct AccountStateTests {
    private func state(_ replaced: [String: String], removing removed: Set<String> = []) throws -> AccountState {
        let listing = try listing(listingBody(accountJSON(replacing: replaced, removing: removed)))
        #expect(listing.unreadableAccountCount == 0)
        return try #require(listing.accounts.first).state
    }

    // Os campos que, sozinhos, dão cada estado.
    private let disabled = ["disabled": "true", "status": "\"disabled\""]
    private let signIn = ["requires_sign_in": "true"]
    private let expired = ["access_token_expires_at": "\"2026-12-16T11:59:59Z\""]
    private let unavailable = ["unavailable": "true"]
    private let error = ["status": "\"error\""]

    @Test("cada estado sai do seu campo")
    func eachStateComesFromItsField() throws {
        #expect(try state([:]) == .active)
        #expect(try state(disabled) == .disabled)
        #expect(try state(signIn) == .needsReauthentication)
        #expect(try state(expired) == .tokenExpired)
        #expect(try state(unavailable) == .unavailable)
        #expect(try state(error) == .error)
    }

    @Test("a ordem é fixa: desativada; a precisar de nova autenticação; token expirado; indisponível; com erro")
    func theOrderIsFixed() throws {
        func merged(_ parts: [String: String]...) -> [String: String] {
            parts.reduce(into: [:]) { $0.merge($1) { old, _ in old } }
        }
        #expect(try state(merged(disabled, signIn, expired, unavailable)) == .disabled)
        #expect(try state(merged(signIn, expired, unavailable, error)) == .needsReauthentication)
        #expect(try state(merged(expired, unavailable, error)) == .tokenExpired)
        #expect(try state(merged(unavailable, error)) == .unavailable)
    }

    @Test(
        "um renewal_state a pedir início de sessão é uma conta a precisar de nova autenticação",
        arguments: ["sign_in_required", "expired_sign_in_required"]
    )
    func renewalStateAskingForSignIn(renewalState: String) throws {
        #expect(try state(["renewal_state": "\"\(renewalState)\""]) == .needsReauthentication)
    }

    @Test(
        "os outros valores de renewal_state, e um valor novo, não mudam o estado",
        arguments: ["retry_scheduled", "renewal_verified", "awaiting_first_renewal", "disabled", "brand_new_state"]
    )
    func otherRenewalStatesChangeNothing(renewalState: String) throws {
        #expect(try state(["renewal_state": "\"\(renewalState)\""]) == .active)
    }

    @Test("o token está expirado quando a sua hora já passou, e à hora exata")
    func tokenExpiryFollowsTheGivenTime() throws {
        #expect(try state(["access_token_expires_at": "\"2026-12-16T12:00:00Z\""]) == .tokenExpired)
        #expect(try state(["access_token_expires_at": "\"2026-12-16T12:00:01Z\""]) == .active)
        #expect(try state([:], removing: ["access_token_expires_at"]) == .active)
    }

    @Test(
        "a hora lê-se com frações de segundo e com outro fuso",
        arguments: [
            "2026-12-16T11:59:59.5Z", "2026-12-16T11:59:59.123456789Z", "2026-12-16T10:59:59-01:00",
            "2026-12-16T11:59:59.250+00:00",
        ]
    )
    func timestampsWithFractionsAndOffsets(timestamp: String) throws {
        #expect(try state(["access_token_expires_at": "\"\(timestamp)\""]) == .tokenExpired)
    }

    @Test(
        "qualquer outro valor de status é estado desconhecido, sem falhar",
        arguments: ["unknown", "pending", "refreshing", "disabled", "Active", "brand_new_status", ""]
    )
    func anyOtherStatusIsUnknown(status: String) throws {
        #expect(try state(["status": "\"\(status)\""]) == .unknown)
    }

    @Test("o texto de status_message nunca é interpretado")
    func statusMessageIsNeverInterpreted() throws {
        for message in ["token expired", "disabled via management API", "unauthorized (refresh token invalid)", "invalid_grant"] {
            #expect(try state(["status_message": "\"\(message)\""]) == .active)
        }
    }

    // MARK: As pausas por modelo

    @Test("uma pausa por modelo é um cooldown de um modelo com fim no futuro")
    func modelPausesAreModelCooldownsEndingInTheFuture() throws {
        let listing = try listing(listingFixture("pool"))
        let bruno = listing.accounts[1]

        #expect(bruno.modelPauses == [
            ModelPause(model: "claude-opus-5", until: instant("2026-12-16T15:40:00Z"), httpStatus: 429)
        ])
        // A conta continua a servir os outros modelos.
        #expect(bruno.state == .active)
        #expect(bruno.priority == 0)
    }

    @Test("um cooldown da conta inteira, de um âmbito novo ou que acaba à hora dada não é uma pausa por modelo")
    func otherCooldownsAreNotModelPauses() throws {
        let cooldowns = """
            [{"scope": "credential", "reason": "credential_quota", "retry_at": "2026-12-16T15:40:00Z"},
             {"scope": "brand_new_scope", "model_key": "claude-opus-5", "retry_at": "2026-12-16T15:40:00Z"},
             {"scope": "model", "model_key": "claude-sonnet-5", "retry_at": "2026-12-16T12:00:00Z"},
             {"scope": "model", "model_key": "claude-haiku-5", "retry_at": "2026-12-16T12:00:01Z"}]
            """
        let listing = try listing(listingBody(accountJSON(replacing: ["cooldowns": cooldowns])))

        #expect(listing.unreadableAccountCount == 0)
        #expect(listing.accounts[0].modelPauses == [
            ModelPause(model: "claude-haiku-5", until: instant("2026-12-16T12:00:01Z"), httpStatus: nil)
        ])
    }
}
