# Métricas do iPhone pela rede Tailscale

Esta página trata do recetor e dos emissores em Python. Os alertas para agentes a partir da CLI (`fleet monitor`, em Go na mesma pasta) estão em [Monitorização para agentes](../docs/rc56-monitoring.md).

Cada computador envia uma amostra de 15 em 15 segundos para um recetor central. O iPhone lê a lista com um único pedido, mesmo quando há vários computadores. O recetor não precisa de SSH, não percorre a rede e não conhece as chaves dos pools. Um computador só aparece depois de ser registado na configuração. A indicação «Offline» significa que o emissor deixou de comunicar, mesmo que a máquina continue ligada ao Tailscale.

O serviço e os emissores usam Python 3.9 ou posterior, só com a biblioteca padrão. São processos independentes das apps Swift. Os comandos abaixo destinam-se à ativação manual. Não há instalação, arranque automático, base de dados nem histórico.

## 1. Preparar os ficheiros privados

Escolhe uma máquina de confiança que costume estar ligada, com Tailscale Serve e HTTPS disponíveis. Restringe a entrada na porta HTTPS às máquinas e pessoas autorizadas pelas regras da rede. Usa um endereço HTTPS dedicado e confirma que a configuração de Serve não vai substituir outro serviço no mesmo endereço.

Na raiz do repositório, substitui a origem fictícia pelo endereço HTTPS de Serve, o leitor pela identidade de início de sessão no Tailscale e os nomes pelos computadores a monitorizar. Para autorizar mais leitores, repete `--reader`.

```sh
python3 monitoring/configure.py --output "$HOME/.cpa-metrics" \
    --origin https://example.org --reader viewer@example.com laptop server
```

A pasta tem de ser nova e exterior ao repositório. O ficheiro `collector.json` contém os nomes, os leitores e apenas os resumos SHA-256 das credenciais de envio. Cada ficheiro `sender-NOME.json` contém a origem e uma credencial aleatória própria. Transfere por um canal privado apenas o ficheiro de cada emissor para o respetivo computador. Mantém os ficheiros com permissões 600. A máquina central também precisa de um emissor se quiseres ver os seus recursos.

## 2. Iniciar o recetor central

```sh
python3 monitoring/collector.py "$HOME/.cpa-metrics/collector.json"
```

Noutro terminal da mesma máquina, publica o serviço apenas na rede Tailscale.

```sh
tailscale serve localhost:8765
```

O recetor escuta apenas em `127.0.0.1:8765`. O proxy [Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve) termina HTTPS e acrescenta a identidade do utilizador. O acesso de leitura exige um único cabeçalho `Tailscale-User-Login` de um leitor configurado. O proxy retira cabeçalhos de identidade enviados pelo cliente. Processos locais conseguem falar diretamente com o recetor e simular esse cabeçalho, pelo que a máquina central deve ter utilizadores locais de confiança. Mantém a porta local privada e não uses Funnel.

## 3. Iniciar um emissor por computador

Copia o ficheiro [sender.py](sender.py) para o computador. Por exemplo, no portátil, na pasta do ficheiro, corre o comando seguinte.

```sh
python3 sender.py "$HOME/.cpa-metrics/sender-laptop.json"
```

Uma falha de ligação descarta a amostra. O ciclo seguinte tenta enviar uma medição nova. Para retirar uma máquina, elimina a entrada respetiva em `machines` no ficheiro do recetor e reinicia-o. Para renovar uma credencial, gera numa pasta nova uma configuração só para essa máquina, substitui a entrada respetiva e o ficheiro do emissor e reinicia os dois processos. Interrompe os processos de primeiro plano com Ctrl+C.

### Escolher o ícone de uma máquina

O emissor deteta o tipo no arranque a partir do modelo do Mac ou dos dados de hardware e do sistema em Linux. Envia apenas o tipo. Para escolher manualmente, acrescenta por exemplo `"icon": "server"` ao objeto de `sender-NOME.json`, mantendo `origin` e `token`, e reinicia esse emissor. Remove o campo para voltar à deteção automática. Um valor inválido impede o arranque.

| Tipo no T3 Code | Valor de `icon` |
|---|---|
| Server | `server` |
| Cloud VM | `cloud` |
| Linux/WSL | `linux` |
| Desktop | `desktop` |
| Laptop | `laptop` |
| Mini PC | `mac-mini` |
| Workstation | `mac-studio` |

O T3 Code não precisa de estar instalado. Atualiza primeiro o recetor, pois a versão anterior recusa campos desconhecidos. O novo recetor continua a aceitar emissores sem ícone.

## 4. Ligar o iPhone

Com o iPhone ligado ao Tailscale, abre **Resources → Machines**, introduz a mesma origem HTTPS em **Metrics URL** e guarda. O iPhone não precisa de uma credencial de envio. A última amostra vive apenas na memória do recetor. Ao reiniciar, as máquinas registadas ficam sem leitura até ao próximo envio.

## O que se mede

| Campo | Como é obtido |
|---|---|
| CPU | Percentagem ocupada durante cerca de um segundo por ciclo. Em Linux usa diferenças dos contadores de `/proc/stat`, excluindo idle e espera de I/O. Em macOS usa a segunda leitura de `iostat`, só com as colunas de CPU, e subtrai a percentagem inativa a 100. |
| RAM | Bytes usados e totais. Em Linux usa `MemTotal - MemAvailable`. Em macOS estima o uso pelas páginas ativas, fixas e comprimidas, descontando as purgáveis. O resultado pode divergir do Monitor de Atividade. |
| Swap | Espaço usado e total reservado em bytes. Em Linux usa `SwapTotal - SwapFree` e `SwapTotal` de `/proc/meminfo`. No Mac usa os campos de utilização e total de `vm.swapusage`. A reserva do macOS é dinâmica. |
| Disco | Espaço disponível ao utilizador e capacidade do volume que contém `/`, em bytes. A barra mostra a percentagem ocupada e o número indica os GB livres. No Mac o resultado pode divergir do Finder, que também pode considerar espaço recuperável. |
| Leitura e escrita | Bytes por segundo durante cerca de um segundo por ciclo, somados para a máquina. Em Linux usa os setores de 512 bytes dos discos inteiros de `/sys/block` com um dispositivo associado. No Mac usa os contadores de `IOBlockStorageDevice` e exclui interfaces virtuais. Dispositivos novos ou com contadores reiniciados precisam de duas leituras válidas. |
| Rede | Bytes recebidos e enviados por segundo numa amostra de cerca de um segundo. Soma interfaces físicas habituais Ethernet e Wi-Fi e exclui túneis e loopback para evitar duplicação. Interfaces com nomes não convencionais podem ficar de fora. Uma interface nova ou com contadores reiniciados só entra com duas leituras válidas. |
| Pressão no Linux | `some avg10` de `/proc/pressure/cpu`, `memory` e `io`. É a média de pressão PSI a 10 segundos, com pelo menos uma tarefa à espera. A pressão de disco reflete espera de I/O. Um kernel sem PSI deixa os respetivos valores sem leitura. |
| Pressão de memória no macOS | O nível do sistema vem de `kern.memorystatus_vm_pressure_level` quando disponível. |
| Pressão de CPU estimada no macOS | Carga média de um minuto dividida pelo número de CPUs lógicas, em conjunto com a utilização de CPU da amostra. «Warning» exige pelo menos 1 tarefa por CPU e 80% de utilização. «Critical» exige pelo menos 1,5 e 95%. Abaixo desses limites fica «Normal». |
| Pressão de disco estimada no macOS | O emissor divide a soma dos tempos de leitura e escrita de `IOBlockStorageDriver` pelo número de operações concluídas entre as duas leituras dos débitos. Com contadores válidos, um disco inativo ou uma média inferior a 10 ms dá «Normal». A partir de 10 ms dá «Warning» e a partir de 50 ms dá «Critical». |

## Contrato de rede

Atualiza primeiro o recetor e depois os emissores. A utilização de swap usa o par opcional `usedSwapBytes` e `totalSwapBytes`. Dois zeros indicam que o sistema não reservou swap. A ausência do par dá «No reading».

Os campos opcionais `cpuPressureEstimate` e `diskPressureEstimate` aceitam `normal`, `warning` ou `critical`. Uma estimativa e a percentagem PSI do mesmo recurso são mutuamente exclusivas. Sem contadores válidos, a estimativa falta e a Fleet mostra «No reading». As estimativas refletem a carga e o tempo médio das operações, sem medir diretamente a espera das tarefas.

A capacidade de disco usa o par `freeDiskBytes` e `totalDiskBytes`. As velocidades usam `diskReadBytesPerSecond` e `diskWriteBytesPerSecond`. Todos estes dados são opcionais. A Fleet mostra «No reading» onde faltam medições, incluindo as de emissores anteriores.

- **POST /v1/sample** aceita JSON até 4096 bytes e a credencial do emissor em `Authorization: Bearer …`. A máquina é identificada pela credencial. O corpo contém pelo menos uma medição e pode incluir `icon`. O nome, o identificador e a hora ficam de fora. Uma amostra aceite substitui a anterior e devolve 204.
- **GET /v1/resources** devolve 200 e um objeto `machines` conforme a amostra do iPhone. Cada entrada contém `id`, `name` e, depois de receber uma amostra, `ageSeconds`. A idade é calculada pelo relógio monotónico do recetor. O ícone da última amostra, quando presente, continua visível mesmo depois de as medições expirarem aos 45 segundos. Um valor ausente e uma medição de zero têm significados distintos.
- Uma identidade ou credencial recusada recebe 403. Uma amostra inválida recebe 400, demasiado grande recebe 413 e um tipo de conteúdo incorreto recebe 415. A resposta não inclui credenciais nem detalhes do erro.

Os testes usam relógio, respostas HTTP, contadores e configurações fictícios. Não contactam a rede nem consultam recursos reais.
