"""Arranque de teste do agente com identidade fictícia. Não lê a identidade real da máquina.

Uso: fake_agent.py IDENTIDADE.json PAUSA. Lê o mesmo stdin que o BOOTSTRAP do controlador.
`sessions` na identidade simula os processos do Claude Code. Com PAUSA > 0 atrasa a resposta, para simular o corte do cliente depois do arranque.
"""

import hashlib
import json
import sys
import time

identity, pause = sys.argv[1], float(sys.argv[2])
stdin = sys.stdin.buffer
source = stdin.read(int(stdin.readline()))
agent = {"__name__": "fleet_compute_agent_test"}
exec(compile(source, "fleet-compute-agent", "exec"), agent)


def facts():
    with open(identity) as handle:
        return json.load(handle)


def sessions():
    """Como se estes IDs de sessão Anthropic estivessem no ambiente de processos do utilizador."""
    return {hashlib.sha256(s.encode()).hexdigest() for s in facts().get("sessions", [])}


agent["machine_facts"] = facts
agent["provider_sessions"] = sessions
if pause:
    emit = agent["emit"]

    def slow(doc):
        time.sleep(pause)
        emit(doc)

    agent["emit"] = slow
sys.exit(agent["main"]())
