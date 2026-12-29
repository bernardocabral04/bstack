# Acesso temporário ao laboratório RC32

O [adaptador](fleet-lab) implementa os dois contratos de [provisionamento](../../scripts/rc32_cloud_hooks.py) em processos separados com um diário privado comum. Só serve uma máquina de laboratório na geração 1. Os testes usam respostas simuladas da API Tailscale e do catálogo Work. O RC34 confirmou a emissão e revogação reais, a identidade do nó efémero e a consulta ao catálogo. Nessa prova, o nó saiu por logout. No RC35 o controlador retirou o nó pela identidade registada durante o atraso do logout. O adaptador também confirmou uma inferência real pelo CPA Work.

## Política do operador

Usa uma pasta absoluta nova por ensaio, com modo `0700`, fora de repositórios e sem ligações simbólicas. A pasta contém três ficheiros privados do operador com modo `0600`.

- `config.json` identifica a máquina, a etiqueta já autorizada, o nome DNS do tailnet e o endereço Tailscale do CPA Work verificado no inventário. Exemplo fictício abaixo.
- `tailscale.token` contém um token de acesso temporário da API para a etiqueta de laboratório, limitado à gestão das chaves de autenticação e dos dispositivos necessários. O adaptador não cria clientes OAuth, etiquetas ou regras de rede.
- `work.key` contém a credencial do intermediário Work. Fica no controlador, fora do pacote entregue à VM. Por omissão permite até três consultas de `/v1/models` na porta 8318 para confirmar a presença de `claude-haiku-5-5`.

```json
{"name":"rc32-0123456789","tag":"tag:fleet-lab","tailnet":"lab.ts.net","workHost":"100.80.1.1"}
```

No RC35, `work.inference: true` na política do operador acrescenta `inference: true` à configuração do adaptador. Permite um único pedido a `/v1/messages`, com modelo e texto fixos e um desafio aleatório. O adaptador grava a intenção antes do envio e exige a resposta exata e o fim do fluxo. Se a resposta se perder, conserva a marca e recusa um segundo envio.

Na política privada do controlador, fixa o SHA-256 do executável nas duas entradas. Usa `[caminhoAbsolutoDoExecutável, pastaPrivada, "tailnet"]` em `tailnet.hook.argv` e termina com `"cpa"` em `cpa.hook.argv`. Define `tailnet.maxTtlSeconds` como 1800 e `cpa.maxCatalog` como 3. O nome da máquina e a etiqueta têm de coincidir nos dois ficheiros. O operador controla a proveniência do endereço e dos ficheiros. A CLI de produção não carrega esta configuração por omissão.

## Limites e fecho

- O adaptador pede uma chave de utilização única válida por 900 segundos e um nó efémero com uma etiqueta. Se faltar o token ou falhar a primeira leitura dos nós, recusa a emissão com código 3 sem gravar uma intenção. Regista a intenção antes do POST. Uma intenção anterior sem resposta continua incerta, mesmo sem token, com código 5. Uma resposta em falta impede nova emissão. Confirma o estado da chave na consola pelo nome exato do ensaio se não houver recibo.
- A autorização Work de laboratório dura 20 minutos. É emitida durante a verificação das integrações. O adaptador não altera as chaves de gestão do CPA. A autorização de laboratório e a chave de entrada da VPN ficam na pasta privada até à revogação. A saída de uma emissão destina-se exclusivamente ao controlador.
- O fecho retira apenas o nó com a identidade registada e confirmada por nova leitura. Um nó diferente ou um resultado ambíguo bloqueiam a remoção. Confirma o fecho no controlador e a ausência do nó antes de retirar os ficheiros temporários da prova. A revogação dos acessos de laboratório não revoga o token de API do operador.
- Os [testes locais](test_lab.py) cobrem a perda da confirmação de criação, colisões de nomes, troca de identidade, permissões, rotação de âmbito, limites de utilização e revogação. Para repetir usa `python3 -B -m unittest discover -s adapters/lab`.
