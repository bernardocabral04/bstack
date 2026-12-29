# Arquitetura e recuperação

[Início](../README.md) · [Entregas](roadmap.md)

## Desenho proposto

Começar com um binário Go para macOS e Linux. A consulta inicial lê os dados existentes através de um adaptador. O mesmo binário ganha depois o modo `fleet daemon` para sobreviver ao fim de uma conversa ou à saída da CLI. Manter os auxiliares Python onde já existem testes e substituí-los por operação, à medida que a equivalência for demonstrada.

| Componente | Responsabilidade | Limite |
| --- | --- | --- |
| CLI | Validar pedidos, mostrar o plano, submeter operações e consultar resultados | Pode desligar-se sem perder a operação já aceite. |
| Coordenador | Comparar estado desejado e observado, gerir reservas, prazos, custos e recuperação | Um escritor numa base SQLite local, inicialmente no Ryzen. Nunca partilhar o ficheiro por rede. |
| Executor local ou SSH | Identificar o anfitrião, medir recursos e aplicar ações delimitadas | Verificar a chave e a identidade do destino. Manter a admissão e os limites locais até durante a migração. |
| Adaptador do fornecedor | Criar ou localizar uma sessão, observar, reativar e terminar o recurso | Declarar explicitamente o que requer o Mac ou intervenção pessoal. |
| Integrações | Configurar Agent Home, rede, T3, Desktop e referência CPA no lado aplicável | Usar as interfaces permitidas por cada sistema e verificar o efeito. |
| Autoridade de confiança | Admitir identidades, aprovar políticas, revogar e bloquear novos vínculos | Independente dos agentes com acesso integral. Requisito antes de incluir máquinas pessoais. |

A escolha do Ryzen depende de disponibilidade medida, cópias de segurança testadas e isolamento dos poderes administrativos. Se o T3 puder manipular o coordenador ou obter as chaves de confiança, separar o controlo privilegiado num ambiente isolado antes de abrir a malha. Se o coordenador cair, a CLI apresenta a última leitura datada. Não inicia alterações, não promove outro escritor e não atribui duas vezes o mesmo trabalho. Os limites de execução e validade continuam aplicáveis localmente.

## Dados e identidade

| Registo | Informação mínima |
| --- | --- |
| Máquina | ID estável Fleet, nome, tipo, fornecedor, referência externa, perfil e revisão desejada, política de admissão. |
| Instância | Geração, ID da sessão, ambiente T3, identidade do nó, arranque Linux quando aplicável, versão instalada e observações com hora e origem. |
| Dispositivo | Cenário de teste, ligação ao controlador e capacidade como cliente. Sem fila de execução. |
| Operação | ID do pedido, resumo dos argumentos, destino, etapa, tentativa, prazo, custo reservado, resultado e prova sanitizada. |
| Reserva e trabalho | Recurso, titular, geração da reserva, validade, limites, progresso, estado de execução e referência à cópia recuperável. |
| Ligação dirigida | Origem e destino com geração, âmbito desejado e observado, transporte, validade, última prova e revogação. |

O nome e a porta nunca bastam para identificar uma máquina. Uma nova sessão pode exigir uma nova geração e nova admissão. Uma mudança de arranque, por si só, desencadeia validação da identidade e do estado preservado. Uma divergência inesperada põe o destino em quarentena. A base contém referências aos segredos, com material sensível guardado pelo sistema responsável. Manter eventos sem transcrições, tokens, URLs de autenticação ou conteúdos de projetos.

## Contrato dos adaptadores

Cada operação declara `automatic`, `assisted`, `unsupported` ou `unknown`, requisitos, custo conhecido ou indeterminado e prova observável. A seleção automática exclui capacidades obrigatórias desconhecidas, incompatíveis ou sem autorização. Uma via assistida requer aceitação explícita desse modo.

| Operações | Resultado exigido |
| --- | --- |
| `capabilities / plan` | Perfil compatível, dependências locais, limites de duração e pressupostos de custo, sem criar recursos. |
| `create / adopt / lookup` | Uma referência externa inequívoca, ou indicação de que falta autenticação ou confirmação. |
| `observe / wake` | Estado do fornecedor separado da identidade e saúde do sistema convidado. Reativar apenas quando suportado. |
| `bootstrap / verify` | Versões, capacidades efetivas, alterações e testes do perfil resolvido. |
| `release / lookup` | Prova de que o recurso gerido terminou, ou estado pendente se não for possível confirmar. |

- **Local e SSH** integram equipamento existente. Retirar do inventário preserva o anfitrião, os projetos e a configuração externa.
- **Anthropic** começa pela sessão descartável já estudada. Verificar os mecanismos suportados para criar, autenticar, observar e terminar. Se usar o perfil Main no Mac, reservar o cliente, validar conta e dispositivo e fechar apenas os separadores próprios.
- **OpenAI** exige validação independente de cada operação, rede, persistência, limites e custos. A existência de uma sessão de programação não comprova que aceite um executor T3 permanente.
- **Simulador** reproduz atrasos, reinícios, perdas de resposta, expiração e falhas parciais sem usar contas reais.

## Ciclo de uma operação

1. **Planear.** Resolver perfil e versão, política, orçamento máximo, duração e dependências. Uma ação com custo desconhecido fica pendente de decisão. Atribuir ID antes do primeiro efeito externo.
2. **Reservar.** Obter capacidade de CPU, RAM, fila e portas distintas. Revalidar após a espera. Distinguir espera por vagas de bloqueios por carga, memória ou identidade. Adquirir recursos transitórios só quando necessários e libertá-los em caso de falha.
3. **Criar ou associar.** Gravar a intenção antes do pedido. Com o mesmo ID e os mesmos argumentos devolver a operação existente. Recusar argumentos diferentes. Se a resposta se perder, procurar pelo ID ou pela referência do fornecedor. Sem prova, marcar `uncertain` e bloquear reenvio, novo login e substituição especulativa.
4. **Configurar.** Preparar ferramentas, projeto e T3 no destino. Do lado local reservar os endereços, preparar o acesso privado, verificar perfis e Gateway e associar o Desktop quando pedido. Manter uma lista dos recursos criados por esta operação.
5. **Verificar.** Comparar identidade e versões, testar execução e a [malha](mesh.md). Só `ready` recebe trabalho. Estados `pending_user` e `blocked` identificam a etapa e a próxima ação possível. Retomar a partir da primeira etapa por comprovar.
6. **Manter.** Verificar separadamente fornecedor, reserva, recetor, nó, transporte, HTTP local, T3 e execução. Usar períodos e tolerâncias por perfil, com tentativas espaçadas e limitadas. Respeitar o prazo do fornecedor e o orçamento. Evitar mensagens artificiais para prolongar sessões.
7. **Retirar.** Parar admissões, recolher o trabalho, revogar as ligações e libertar recursos próprios. Confirmar o fecho do recetor, unidade, ponte, nó e sessão gerida. Manter `cleanup_pending` enquanto faltar prova, incluindo eventual faturação. Perante indícios de compromisso, isolar imediatamente antes da recolha.

## Recuperação observável

| Evidência | Decisão |
| --- | --- |
| Recetor indisponível ou temporizador expirado | Recuperar a medição. O estado da VM permanece desconhecido. Comparar os prazos do executor e do serviço com a janela de observação e a margem de limpeza. |
| Recetor ativo, nó invisível | Procurar falha de transporte ou informação do fornecedor. O último recibo marca o fim da visibilidade. |
| HTTP responde com erro | Registar estado e hora. Verificar o serviço e a aplicação antes de atuar na rede. |
| T3 parado, identidade confirmada | Recuperar apenas o processo necessário. Revalidar a conversa existente e o acesso de execução. |
| Novo arranque com estado persistente | Reaplicar apenas o necessário, confirmar o projeto, o histórico e as ligações. |
| Perda da instância confirmada | Bloquear a geração anterior, reconciliar operações e recuperar a última cópia externa testada numa substituta autorizada. |
| Mac indisponível | Deixar pendentes os passos que exigem Main ou Desktop. As operações independentes podem continuar. |

Guardar progresso fora da VM antes de operações dispendiosas. Uma reserva expirada impede efeitos tardios através da verificação da geração pelo executor. Se o sistema externo não a suportar, reconciliar o efeito antes de nova execução. A perda do disco sem cópia recuperável exige reportar a lacuna. Medir tempo até ficar pronto, interrupção observada pelo cliente, tempo de recuperação, trabalho perdido, custo, intervenções e duplicados por fornecedor.
