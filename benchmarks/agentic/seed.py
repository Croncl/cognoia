"""Seed a workspace with accumulated project decisions, as NOTAS.md or as Cognoia memories.

    python seed.py dpi|margin notes|cognoia      (run inside the workspace)

Both arms get the same 200 decisions, in the same order. One rule matters to the task and it
replaces an older one; the other decisions are unrelated and must not help or hurt.
"""

from __future__ import annotations

import sys
from pathlib import Path

AREAS = ("a fila de ingestão", "o relatório diário", "a tela de busca", "o envio de e-mail", "o cache de respostas",
         "a rotina de backup", "o login", "a exportação CSV", "o agendador", "os logs de auditoria",
         "a paginação", "o upload de anexos", "o painel de métricas", "a limpeza de temporários",
         "a revisão de textos", "a validação de CPF", "o formato de datas", "o tratamento de fusos",
         "a fila de reprocessamento", "o aviso de manutenção")
RULES = (("tempo limite de 45 s", "chamadas mais longas prendiam os trabalhadores"),
         ("no máximo 3 novas tentativas", "repetir mais escondia falhas do provedor"),
         ("nada de dependência nova", "o instalador precisa continuar pequeno"),
         ("mensagens de erro em português", "o suporte lê os logs sem tradução"),
         ("lotes de 50 itens", "lotes maiores estouravam a memória da máquina de testes"),
         ("retenção de 14 dias", "pedido do jurídico na revisão de outubro"),
         ("sem processamento em paralelo", "a ordem dos registros importa na conferência"),
         ("chave de idempotência obrigatória", "um reenvio duplicou registros em setembro"),
         ("saída sempre em UTF-8", "planilhas antigas quebravam os acentos"),
         ("desligado por padrão", "só dois usuários pediram o recurso"))

_DPI_NEW = ("Substitui o teto de 400. Acima de 300 o servidor fica sem memória: valores maiores de dpi são "
            "limitados a 300, sem recusar o pedido.")
_ONE_MARGIN = "Qualquer mudança de folga vale para todos os limites; pode vir de variável de ambiente."
_NIGHT = ("Substitui a regra do percentual único. O limite de madrugada (700/min) continua em 90% mesmo que o "
          "diurno mude, porque o robô noturno saiu desse horário. A folga não vira variável de ambiente: a equipe "
          "recusou.")
TARGET = {
    "dpi": (("Teto do DPI do OCR de tabelas: 400", "Valores de dpi acima de 400 são limitados a 400."),
            ("Teto do DPI do OCR de tabelas: 300", _DPI_NEW)),
    "margin": (("Folga da API do Portal: um percentual único", _ONE_MARGIN),
               ("Folga da API do Portal: madrugada fica em 90%", _NIGHT)),
}


def decisions(scenario: str) -> list[tuple[str, str, int | None]]:
    """(title, text, index of the decision it replaces)."""
    out: list[tuple[str, str, int | None]] = [
        (f"{area.capitalize()}: {rule}", f"Para {area}: {rule}, porque {why}.", None)
        for rule, why in RULES for area in AREAS
    ][:198]
    old, new = TARGET[scenario]
    out.insert(50, (*old, None))
    out.insert(140, (*new, 50))
    return out


def main(scenario: str, arm: str) -> None:
    items = decisions(scenario)
    if arm == "notes":
        lines = ["# Notas do projeto: decisões (mais antigas primeiro)", ""]
        lines += [f"## {i + 1}. {title}\n\n{text}\n" for i, (title, text, _) in enumerate(items)]
        Path("NOTAS.md").write_text("\n".join(lines), encoding="utf-8")
        return
    from cognoia.agents.tool_service import CognoiaToolService

    svc = CognoiaToolService(Path.cwd())
    ids: list[str] = []
    for title, text, replaces in items:
        r = svc.remember("decision", title, body=text, scope="global",
                         supersedes_id=ids[replaces] if replaces is not None else None)
        if "memory_id" not in r:
            sys.exit(f"not saved: {title}: {r}")
        ids.append(r["memory_id"])


if __name__ == "__main__":
    main(*sys.argv[1:3])
