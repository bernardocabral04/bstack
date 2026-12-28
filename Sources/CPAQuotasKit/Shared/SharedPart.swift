// `Shared`: os tipos que as partes partilham.
//
// Não é uma oitava parte: é o sítio dos tipos do domínio que mais de uma parte
// usa, como o pool, o provider e o nível do pool. Não conhece nenhuma parte e
// não tem costuras.
//
// O sentido das dependências entre as partes (PKG-3) é uma regra de revisão,
// não do compilador:
//
//   ponto de entrada (`CPAQuotas`)   o único que cria os adaptadores reais e que
//                                    nomeia quem aloja o painel
//   `Views`                          não nomeia o transporte, o Keychain nem quem as aloja
//   `Store` · `Actions` · `Notifications` · `Reader`
//                                    declaram as costuras e os adaptadores reais
//   `Rules` · `Design`               não conhecem a costura de nenhuma outra parte:
//                                    nem o leitor, nem a loja, nem o transporte, nem o relógio
//   `Shared`                         não conhece nenhuma parte
