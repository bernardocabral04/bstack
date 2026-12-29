# Adaptador de threads T3 · `fleet-thread`

Corre uma thread T3 completa na própria máquina ou numa VM com o mesmo ficheiro instalado, por SSH com chave fixada. O ficheiro é autónomo e pode ser copiado sozinho pelo instalador. O contrato, a prova de identidade e arranque, o modo remoto e os limites estão em [docs/thread.md](../../docs/thread.md).

```sh
printf '%s\n' "$pedido" | adapters/thread/fleet-thread
fleet-thread --digests     # no destino: resumos a fixar no controlador
cd adapters/thread && PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests
```
