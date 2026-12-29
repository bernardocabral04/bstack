# Revogar ferramentas de uma geração · RC59

Prova · [Quórum](rc56-ha.md) · [Contrato das ferramentas](inference.md#ferramentas-com-efeitos-externos)

O [controlo de efeitos](../scripts/continuity/vault_effect.py) corre no recetor que tem acesso à ferramenta. Cada pedido exige autorização da maioria que guarda os checkpoints. É uma opção de instalação. A configuração diária e as ferramentas que o operador já autorizou diretamente mantêm o comportamento anterior.

## Preparação

1. Atualiza em conjunto os recetores, os clientes e o controlador antes de permitir efeitos. Versões antigas podem ignorar uma operação pendente. Cria o primeiro checkpoint e confirma a identidade da máquina autorizada.
2. Mantém o executável real e os seus acessos exclusivamente no destino de confiança. Usa um adaptador autónomo que aceite apenas operações de negócio permitidas, tenha um efeito terminal por chave, grave o recibo no destino e responda a `lookup` sem escrever. Todos os caminhos de acesso a esse mesmo efeito têm de usar a mesma autoridade e o mesmo espaço de chaves. Um processo com acesso direto ao serviço contorna este controlo.
3. No recetor, prepara um ficheiro privado por ferramenta e titular fora do checkout. Usa pastas com modo 0700 e ficheiros com modo 0600. A identidade e o caminho de quórum têm de corresponder ao trabalho. A primeira geração usa `claimantSha256` vazio. Nas seguintes, fixa o SHA-256 do texto hexadecimal minúsculo dos 32 bytes de posse da substituta confirmada. O segredo de posse fica na substituta. Confirma o resumo e a máquina por um canal independente antes de conceder o acesso.

```json
{
  "version": 1,
  "job": "lab",
  "threadId": "thread-demo",
  "generation": 1,
  "claimantSha256": "",
  "quorum": "/srv/fleet-lab/quorum.json",
  "tool": "record_note",
  "command": {
    "argv": ["/srv/fleet-lab/fleet-record"],
    "sha256": "SHA256_DO_EXECUTAVEL_REAL"
  }
}
```

4. Dá a cada titular um canal restrito independente, com identidade do anfitrião fixada. A única operação no destino é `python3 -ISB /opt/fleet/scripts/continuity/vault_effect.py serve /srv/fleet-lab/tool-1.json`. Usa uma chave exclusiva com comando forçado e sem reencaminhamentos. Nunca reutilizes essa chave para a substituta, para os pares do quórum ou para a administração. A máquina de trabalho não escolhe o executável, a geração nem o ficheiro de política.
5. Na política de inferência, aponta `tools[].path` ao executável de transporte dessa conversa e `tools[].sha256` ao seu resumo. Restringe `threads` a essa conversa. O transporte passa o JSON por stdin, devolve o stdout e o código de saída. O contrato de `apply` e `lookup` mantém-se. O processo Go conserva `effect_unconfirmed` quando não recebe um recibo válido.

## Retirar acesso antes da troca

No destino de confiança, usa o mesmo ficheiro do titular que sai. A revogação cobre todas as ferramentas daquele trabalho e titular, em todos os recetores.

```sh
umask 077
gate=/opt/fleet/scripts/continuity/vault_effect.py
policy=/srv/fleet-lab/tool-1.json
python3 -ISB "$gate" revoke "$policy"
python3 -ISB "$gate" status "$policy"
```

- Exige uma resposta com maioria, `revoked: true` e `pending: null`. A revogação impede novas operações e anula uma reserva que ainda não recebeu autorização de envio. Uma mensagem atrasada para a geração anterior não revoga a substituta.
- Com `pending` preenchido, `revoke` devolve código 5. A permissão para novos pedidos já foi retirada. O efeito anterior pode ter ocorrido. O selo, a tomada de posse e a reemissão ficam bloqueados. A paragem de um processo e a ausência de um ficheiro não provam que o efeito foi cancelado.
- Para obter o recibo em falta, usa apenas o identificador pendente e o adaptador original. A operação administrativa seguinte só aceita `lookup`. Depois, volta a consultar `status`.

```sh
printf '{"version":1,"action":"lookup","tool":"record_note","requestId":"%s"}\n' "$ID_PENDENTE" |
  python3 -ISB "$gate" reconcile "$policy"
```

Se não houver prova terminal, preserva a operação para investigação. Não voltes a executar `apply` nem edites a base. Confirma o corte dos restantes acessos e dos processos antes de usar `fencedThrough`. A CLI não atribui esse consentimento pela perda de conectividade. Após o selo ou a transferência, o canal antigo é recusado mesmo que continue ligado.

## Garantias e limites

- A maioria confirma primeiro a reserva e depois a autorização de envio. Há no máximo um efeito por concluir por trabalho. As chaves confirmadas permanecem deduplicadas entre gerações. São guardados identificadores e resumos, até 1 024 recibos por trabalho. Atingido o limite, novas aplicações param. Não se apagam recibos para abrir vagas.
- Enquanto a ferramenta corre, o controlo volta a consultar a maioria após esperas de 400 ms. Se perder autorização, tenta terminar o grupo local da ferramenta. Uma consulta bloqueada durante dois segundos também desencadeia a paragem. Estes prazos não garantem o instante de corte de um serviço remoto. Uma ação já aceite pode terminar. É por isso que a transferência exige a resolução das ações pendentes.
- Se o próprio controlo morrer, um processo filho pode sobreviver. A maioria mantém a intenção. A recuperação de desastre a partir de uma minoria pode perder recibos e mantém os efeitos bloqueados com `effects_need_review`. Exige reconciliação externa antes de preparar uma nova autoridade.
- A proteção abrange apenas as ferramentas cujo único acesso é este canal. Não termina agentes arbitrários, não cancela operações já aceites por terceiros e não deduplica pedidos semanticamente iguais com identificadores diferentes.
