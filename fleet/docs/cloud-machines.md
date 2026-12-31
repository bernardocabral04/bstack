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

Criar uma máquina demorou 53 segundos com um perfil de trabalho e 70 com o perfil completo, em 31 de dezembro de 2026.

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

Uma sessão adormece poucos minutos depois da última mensagem. Os ficheiros ficam, os processos param. `fleet cloud keep` envia uma mensagem antes disso e acorda as que deixaram de responder. Usa a linha de comandos do Claude Code, com o login da pasta indicada em `login`, e recorre ao browser só se a máquina não voltar sozinha. Agenda-o uma vez por minuto. Com `keeper` definido, as mensagens saem dessa máquina, que deve estar sempre ligada, e `keep` fica como reserva. Essa máquina precisa de um login próprio em `~/.local/state/fleet/cloud-beat/login`.

## Preparar

- **Configuração.** Copia o [exemplo](../examples/cloud.json) para `~/.config/fleet/cloud.json`, com modo `0600`. As chaves ficam em ficheiros à parte, também `0600`.
- **Repositório.** Cria um repositório privado com o nome indicado, um `.claude/settings.json` que chame `python3 -I "$CLAUDE_PROJECT_DIR/node.py" hook` em `SessionStart` e `UserPromptSubmit`, e corre `fleet cloud publish`.
- **Ambiente alojado.** Cria-o com o nome indicado e autoriza `*.tailscale.com` e os gestores de pacotes.
- **Rede.** Declara a etiqueta e uma credencial OAuth só com escrita de `auth_keys`. Abre as portas 19000 e 22 das máquinas da cloud, a porta do controlador (18881) a partir da máquina que corre o Fleet, os pools e as portas 3775 e 22 das outras máquinas. As máquinas da cloud usam o SSH do Tailscale, que precisa de uma regra própria.
- **Login.** Corre `CLAUDE_CONFIG_DIR=PASTA claude auth login` com a conta que abre as sessões.
- **Publicação.** `fleet cloud publish` instala também o programa que recebe os pushes nas máquinas de `publishers` e o serviço que mantém as sessões acordadas na de `keeper`. As primeiras precisam de `git` e de `gh` com sessão iniciada.
- **Porta do T3.** O T3 escuta só em loopback. `fleet cloud gate` abre-o nesta máquina a quem tenha a etiqueta. Nas outras corre [cloud_gate.py](../adapters/anthropic/fleet_anthropic/cloud_gate.py) com o endereço, a porta e a etiqueta.

## Limites

- **Acesso total.** Um agente numa máquina ligada pode lançar trabalho em qualquer outra e entrar nela por SSH. Liga só máquinas em que confias. `off` termina os acessos dos dois lados.
- **Trabalho por guardar.** O fornecedor pode retirar uma sessão parada. Guarda o trabalho no Git.
- **GitHub.** A rede da sessão alojada deixa ler os repositórios da conta e recusa o push e a API dos que não estão associados à sessão. `git push` e `gh` passam por SSH para a primeira máquina de `publishers` que responder, que publica com a conta do dono. Um ficheiro local só é aceite em `--body-file` e `--notes-file`. `gh pr checkout` corre na própria máquina.
- **Uma só sessão com um só repositório.** Com vários repositórios, o fornecedor não carrega os hooks.
- **Conta.** O uso segue os termos e os limites do plano da conta que abre as sessões.
