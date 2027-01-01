# Máquinas da cloud no T3 Code

[Início](../README.md) · [Adaptador Anthropic](../adapters/anthropic/README.md)

`fleet cloud` usa sessões alojadas do Claude Code como máquinas do T3 Code. Cada uma recebe um perfil do Agent Home, com contextos, skills, plugins, projetos e pools, e liga-se às outras máquinas do dono.

```sh
fleet cloud create cloud-1 work     # abre, liga à rede e ao T3, instala o perfil
fleet cloud list                    # o que responde agora
fleet cloud setup cloud-1           # volta a enviar o perfil e as chaves dos pools
fleet cloud mesh                    # liga cada máquina a todas as outras
fleet cloud off cloud-1             # retira os acessos e deixa de a manter
```

Criar uma máquina demorou entre 53 e 76 segundos, conforme o perfil, em 31 de dezembro de 2026 e 1 de janeiro de 2027. Não precisa de browser. Dentro de uma máquina da cloud, `fleet cloud` funciona da mesma forma.

Dentro de uma máquina da cloud, os grupos do Fleet correm comandos nas outras.

```sh
fleet run --pool local --home -- gh pr merge 12 --repo dono/projeto --squash
```

O pedido vai por SSH à primeira máquina de `publishers` que responder. É ela que conhece os grupos e escolhe o destino. A pasta atual não existe lá, por isso `--home` é obrigatório e o comando indica caminhos completos ou o repositório.

## Como funciona

1. O Fleet abre uma sessão a partir de um repositório privado que contém só o programa [cloud_node.py](../adapters/anthropic/fleet_anthropic/cloud_node.py). Um hook desse repositório corre em cada arranque e em cada mensagem.
2. O hook responde às mensagens `fleet wake` e `fleet join` e bloqueia-as antes de chegarem ao modelo. Arranca o T3, o Tailscale em modo utilizador e um pequeno servidor para o controlador.
3. A máquina entra na rede privada com uma chave de uso único, efémera e limitada a uma etiqueta.
4. O perfil chega pela rede privada, num pacote Git. Os pools são os que o perfil declara em `config/cpa.json`, e os agentes os que estão em `config.json`.
5. O T3 e os agentes têm uma pasta pessoal própria e um ambiente limpo. Não usam a conta da sessão alojada.

Uma só máquina do dono, a indicada em `controller`, abre as sessões, guarda o estado e as chaves e corre `keep` uma vez por minuto. Nas outras, `fleet cloud` pede-lhe tudo por SSH. Convém que esteja sempre ligada.

Uma sessão adormece poucos minutos depois da última mensagem. Os ficheiros ficam, os processos param. `keep` envia uma mensagem antes disso e acorda as que deixaram de responder. As sessões são abertas e acordadas pela linha de comandos do Claude Code, com um login próprio.

## Preparar

- **Configuração.** Copia o [exemplo](../examples/cloud.json) para `~/.config/fleet/cloud.json`, com modo `0600`. As chaves ficam em ficheiros à parte, também `0600`.
- **Repositório.** Cria um repositório privado com o nome indicado, um `.claude/settings.json` que chame `python3 -I "$CLAUDE_PROJECT_DIR/node.py" hook` em `SessionStart` e `UserPromptSubmit`, e corre `fleet cloud publish`.
- **Ambiente alojado.** Cria-o em claude.ai/code, autoriza `*.tailscale.com` e os gestores de pacotes, e indica o seu ID em `environmentId`. `/remote-env` mostra-o na linha de comandos.
- **Rede.** Declara a etiqueta e uma credencial OAuth só com escrita de `auth_keys`. Abre as portas 19000 e 22 das máquinas da cloud, a porta 18881 a partir do controlador, os pools e as portas 3775 e 22 das outras máquinas. As máquinas da cloud usam o SSH do Tailscale, que precisa de uma regra própria.
- **Controlador.** Na máquina indicada em `controller`, põe um `cloud.json` com `controller` vazio, a mesma lista de máquinas vista a partir dela (sem `ssh` na própria), as chaves dos pools, a credencial da rede e o executável Linux do Fleet. Corre lá `CLAUDE_CONFIG_DIR=PASTA claude auth login`, com a conta que abre as sessões. Precisa de `git`, de `gh` com sessão iniciada, do T3, do Tailscale e de SSH para as outras.
- **Instalar.** `fleet cloud deploy` instala lá o controlador e o agendamento. `fleet cloud publish` envia o programa das máquinas e o que recebe os pushes em `publishers`.
- **Porta do T3.** O T3 escuta só em loopback. `fleet cloud gate` abre-o nesta máquina a quem tenha a etiqueta. Nas outras corre [cloud_gate.py](../adapters/anthropic/fleet_anthropic/cloud_gate.py) com o endereço, a porta e a etiqueta.

## Limites

- **Acesso total.** Um agente numa máquina ligada pode lançar trabalho em qualquer outra e entrar nela por SSH. Liga só máquinas em que confias. `off` termina os acessos dos dois lados.
- **Trabalho por guardar.** O fornecedor pode retirar uma sessão parada. Guarda o trabalho no Git.
- **GitHub.** A rede da sessão alojada deixa ler os repositórios da conta e recusa o push e a API dos que não estão associados à sessão. `git push` e `gh` passam por SSH para a primeira máquina de `publishers` que responder, que publica com a conta do dono. Um ficheiro local só é aceite em `--body-file` e `--notes-file`. `gh pr checkout` corre na própria máquina.
- **Uma só sessão com um só repositório.** Com vários repositórios, o fornecedor não carrega os hooks.
- **Conta.** O uso segue os termos e os limites do plano da conta que abre as sessões.
