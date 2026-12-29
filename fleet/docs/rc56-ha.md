# Checkpoints em vários recetores · RC56

[Continuidade](continuity.md) · [Serviço](service.md#saúde) · Provas num só Mac · Provas entre duas máquinas

**Com três recetores, a perda simultânea da máquina de trabalho e de um recetor deixa de perder a última cópia confirmada.** No RC55 havia um só recetor. Agora cada recetor guarda a cópia completa no seu disco e uma alteração só conta depois de a maioria a gravar. Repõe o recetor perdido antes da falha seguinte.

O protocolo entre o controlador e o recetor não mudou. Uma política sem `quorum` continua a usar um só recetor, com o ficheiro e as regras do RC55.

## O que cada resposta garante

Nas instalações com [ferramentas protegidas pelo quórum](continuity-effects.md), `effect_unconfirmed` impede selar ou transferir a geração e reemitir a autorização enquanto o destino não confirmar o efeito pendente. A RC59 testou a revogação com o canal antigo ainda acessível.

| Situação | Significado | O que fazer |
| --- | --- | --- |
| Resposta com `quorum.copies` ≥ `quorum.required` | Confirmada. A maioria gravou em disco | Nada |
| `quorum_unavailable` | Este pedido não propôs nenhuma alteração. Falta maioria | Recupera um recetor e repete |
| `transport_uncertain` | A alteração pode estar gravada numa minoria. Pode vir a ser confirmada ou substituída | Consulta `verify`. Repetir o mesmo pedido é seguro |
| `sequence_regressed`, `sequence_conflict` | O recetor respondeu com uma sequência anterior, ou outro conteúdo, face ao que esta máquina já viu confirmado | Para. Investiga os recetores antes de escrever |
| `generation_fenced`, `generation_sealed` | Um titular antigo, ou já selado, tentou agir | Não insistas nessa máquina |

Quando usa `vaultCommand`, o controlador conserva `quorum_unavailable`, `quorum_required`, `sequence_regressed` e `sequence_conflict` nas recusas confirmadas com código 3. Uma resposta incerta ou não reconhecida continua a dar `transport_uncertain` com código 5.

`vault_quorum.py inspect` mostra o que está num só disco. `copy: "unconfirmed"` indica que esse recetor gravou a cópia sem saber se a maioria também o fez.

## Preparar

Usa três máquinas com discos e alimentação independentes. Nenhuma deve ser a máquina de trabalho. Aplicam-se as regras de [preparação](continuity.md#preparação) sobre `umask 077`, caminhos absolutos e canais autenticados. Os recetores confiam uns nos outros. Quem tiver acesso ao canal `peer` pode alterar o estado, por isso nunca o dês a uma máquina de trabalho.

1. Em cada recetor, cria uma pasta privada vazia e um `quorum.json`. Em `peers`, inclui já os recetores de substituição que conheças. O executável de cada canal é fixado pelo SHA-256.

   ```json
   {
     "version": 1,
     "job": "lab",
     "threadId": "thread-demo",
     "member": "a",
     "directory": "/srv/fleet-lab/store",
     "peers": {
       "b": {"argv": ["/opt/fleet-private/peer", "b"], "sha256": "SHA256_DO_EXECUTAVEL"},
       "c": {"argv": ["/opt/fleet-private/peer", "c"], "sha256": "SHA256_DO_EXECUTAVEL"}
     }
   }
   ```

   No destino, o comando forçado desse canal executa `python3 -ISB …/vault_quorum.py peer /srv/fleet-lab/quorum.json`.

2. Em cada recetor, acrescenta `"quorum": "/srv/fleet-lab/quorum.json"` ao ficheiro de cada geração. O canal da máquina de trabalho continua a executar `vault.py serve` com esse ficheiro.

3. Inicializa os três discos e funda o conjunto a partir de um deles. `init` devolve o identificador do disco, que é novo em cada disco vazio.

   ```sh
   q=/srv/fleet/scripts/continuity/vault_quorum.py
   python3 -ISB $q init /srv/fleet-lab/quorum.json              # em a, b e c
   python3 -ISB $q found /srv/fleet-lab/quorum.json a=DISCO b=DISCO c=DISCO
   ```

   Para converter um recetor RC55, corre `found` nessa máquina e acrescenta `--from /pasta/da/base/antiga`. A base antiga fica marcada e o RC55 passa a recusá-la.

4. Na máquina de trabalho, prepara a política do cliente e usa-a em `vaultCommand`. `state` é uma pasta privada onde fica a sequência mais alta já vista.

   ```json
   {
     "version": 1,
     "job": "lab",
     "threadId": "thread-demo",
     "generation": 1,
     "state": "/srv/job/vault-state",
     "endpoints": [
       {"argv": ["/opt/fleet-private/channel", "a", "one"], "sha256": "SHA256_DO_EXECUTAVEL"},
       {"argv": ["/opt/fleet-private/channel", "b", "one"], "sha256": "SHA256_DO_EXECUTAVEL"},
       {"argv": ["/opt/fleet-private/channel", "c", "one"], "sha256": "SHA256_DO_EXECUTAVEL"}
     ]
   }
   ```

   ```json
   "vaultCommand": {
     "argv": ["/usr/bin/python3", "-ISB", "/srv/fleet/scripts/continuity/vault_client.py", "/srv/job/client.json"],
     "sha256": "SHA256_DO_PYTHON"
   }
   ```

   O resumo em `vaultCommand` cobre o Python. O pacote fixado na política cobre `vault_client.py`, desde que uses o caminho dessa instalação. Numa substituta, define `minimumSequence` com a última sequência confirmada que conheceres. Assim, a máquina nova também recusa uma cópia anterior.

## Recuperar

### A máquina de trabalho e um recetor

1. Confirma o corte da máquina antiga e autoriza a geração seguinte com `fencedThrough`, como na [perda abrupta](continuity.md#perda-abrupta). Basta fazê-lo nos recetores que restam.
2. Corre `restore` ou `follow` na substituta. Só uma máquina fica com a geração. As outras recebem `generation_fenced`.
3. Prepara um recetor vazio, corre `init` e acrescenta-o aos `peers` dos outros. Num recetor que fica, indica o conjunto completo:

   ```sh
   python3 -ISB $q members /srv/fleet-lab/quorum.json b=DISCO c=DISCO d=DISCO
   python3 -ISB $q health /srv/fleet-lab/quorum.json
   ```

Espera por `protection: "confirmed"`. Até lá, com três recetores, outra perda para as escritas. Atualiza depois os `endpoints` das máquinas de trabalho. Um disco vazio com o nome antigo não conta como o recetor antigo. Se `members` terminar com 5, repete-o.

### A substituta morreu antes da primeira cópia

A geração já tem titular, mas ainda não há nenhuma cópia feita por ele. Depois de confirmar o corte, corre `vault_quorum.py reissue quorum.json 2`, com o número dessa geração. O comando anula o titular e devolve um `grant`. Guarda-o em `"grant"` no ficheiro dessa geração nos recetores e corre `restore` noutra máquina. A recuperação exige reconciliação, porque a máquina perdida pode ter trabalhado.

Se já houver uma cópia dessa geração, `reissue` recusa. Usa a geração seguinte.

### Perdeu-se a maioria

Com um só recetor de três não há forma de provar que a sua cópia é a última. O conjunto para e a decisão é do operador.

```sh
python3 -ISB $q inspect quorum.json
python3 -ISB $q recover quorum.json SEQUENCIA SHA256 GERACAO_CORTADA c=DISCO d=DISCO e=DISCO
```

- Indica a sequência e o SHA-256 devolvidos por `inspect`. `GERACAO_CORTADA` é a geração mais alta cujas máquinas foram todas cortadas. Desliga também os recetores perdidos e revoga os seus canais. O Fleet não consegue confirmar esse corte.
- `recover` recusa se ainda houver maioria ou uma cópia mais recente ao alcance. Se este disco souber de uma sequência confirmada que não tem, exige `--accept-loss`.
- A sequência salta para o milhão seguinte, a cópia fica selada e só é reclamável com o `grant` devolvido. `quorum.recovered` conserva a origem. O salto evita dar a um conteúdo novo um número que possa já ter sido confirmado.
- Se a resposta indicar `spread: false`, repete `found` com o mesmo conjunto. Se perderes o `grant`, usa `reissue` com a geração indicada.

## Onde pôr os recetores

A maioria tem de sobreviver à perda de uma máquina inteira, e não só à de um recetor.

| Distribuição de três recetores | Se perderes uma máquina |
| --- | --- |
| Um em cada uma de três máquinas | As escritas continuam |
| Dois numa máquina e um noutra | Continuam se perderes a que tem um. Param se perderes a que tem dois |
| Três na mesma máquina | Param. Só protege contra a perda de um recetor |

Com duas máquinas, a que fica com a minoria nunca confirma nada. Não uses `recover` para contornar uma partição: a maioria pode continuar ativa do outro lado. O ensaio entre o Mac e a Linux Box 2 cobriu a segunda linha. A primeira continua por provar.

Nos canais SSH, esse ensaio usou `ConnectTimeout 3`, `ServerAliveInterval 2` e `ServerAliveCountMax 2`. Com a ligação em silêncio, a outra máquina assumiu em 3,6 segundos.

## Ligação ao modelo existente

| Regra do Fleet | Nos checkpoints |
| --- | --- |
| Geração, selo e `fencedThrough` | As mesmas regras, partilhadas por `vault.py` entre um recetor e vários |
| [Réplica do gestor](operations.md#réplica-do-inventário): o antigo titular nunca regressa | Um recetor substituído fica `superseded` e não volta a votar |
| Um pedido incerto só se reconcilia | A repetição da mesma escrita devolve o resultado já confirmado |
| Estado de proteção do [serviço](service.md#proteção) | `fleet_service.py health --vault /caminho/quorum.json` acrescenta `checkpoints` e passa a `degraded` se faltar uma cópia |

A réplica do gestor continua a ter dois nós e o seu próprio protocolo. A reposição de recetores não é automática.

## Limites

- Três recetores toleram a perda de um de cada vez. Cinco toleram dois. `separatePlaces: false` avisa que há cópias no mesmo sistema de ficheiros da mesma máquina, mas `true` não prova que a alimentação ou a rede sejam independentes.
- Uma cópia por confirmar pode perder-se com a máquina e o recetor que a tinham. O trabalho desde a última confirmação continua dependente do intervalo de `watch`.
- Um disco reposto a partir de uma imagem antiga é recusado quando outro recetor ao alcance se lembra do estado mais recente. Se esse outro também faltar, o recuo pode passar despercebido aos recetores. A marca no cliente e `minimumSequence` são a última defesa.
- Os canais, os acessos e o corte da máquina antiga continuam a cargo do operador. O SHA-256 deteta corrupção e não autentica recetores.
- Cada gravação envia a cópia completa a todos os recetores. Um canal pendurado pode consumir até 24 segundos por fase. Configura um prazo de ligação curto no SSH.

## Módulos a empacotar

`vault.py`, `vault_quorum.py` e `vault_client.py`, os três em `scripts/continuity/`. O serviço usa também `scripts/service/fleet_service.py`. Sem `vault_quorum.py`, uma política com `quorum` é recusada com `quorum_not_packaged` e um só recetor funciona como antes.
