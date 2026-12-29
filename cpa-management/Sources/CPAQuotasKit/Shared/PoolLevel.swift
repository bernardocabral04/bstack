/// O nível do pool: o que o ícone sinaliza por cada pool sem clicar.
public enum PoolLevel: CaseIterable, Hashable, Sendable {
    /// Nada a assinalar.
    case normal
    case attention
    case critical
    /// «Sem dados atuais»: substitui o nível de todos os pools quando a última
    /// consulta bem-sucedida tem mais de 10 minutos, e vale antes da primeira.
    case noCurrentData
}
