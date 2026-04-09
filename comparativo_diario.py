#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
COMPARATIVO DIÁRIO — TI INFRAESTRUTURA
========================================
Tira snapshot dos chamados ativos no Zeev e compara com o snapshot
anterior do mesmo dia (manhã vs tarde) gerando relatório HTML.

Uso:
    python comparativo_diario.py --turno manha      # snapshot matinal (só coleta)
    python comparativo_diario.py --turno tarde      # snapshot + comparativo com manhã
    python comparativo_diario.py                    # idem ao --turno tarde
    python comparativo_diario.py --comparar A.json B.json   # compara dois snapshots

Saídas:
    dados/snapshots/YYYY-MM-DD_manha.json   — snapshot matinal
    dados/snapshots/YYYY-MM-DD_tarde.json   — snapshot vespertino
    relatorios/comparativo_YYYY-MM-DD.html  — relatório do dia
"""

import os, sys, json, time, argparse, requests
from pathlib import Path
from datetime import datetime, date
from dotenv import load_dotenv

DIR = Path(__file__).parent
(DIR / "dados" / "snapshots").mkdir(parents=True, exist_ok=True)
(DIR / "relatorios").mkdir(exist_ok=True)

load_dotenv(DIR / ".env")

ZEEV_URL   = os.getenv("ZEEV_URL",   "https://raizeducacao.zeev.it")
ZEEV_TOKEN = os.getenv("ZEEV_TOKEN", "")
HEADERS    = {"Authorization": f"Bearer {ZEEV_TOKEN}", "Content-Type": "application/json"}

FLOWS = {
    267: "[TI] Solicitacoes Infraestrutura",
    218: "[TI] Infra e Sistemas",
    260: "[P&C] Admissao",
    119: "[P&C] Admissao v1",
    148: "[P&C] Desligamento",
    268: "[Processos] Ticket Raiz",
    211: "[Processos] Ticket Raiz v1",
    102: "[Operacoes] Compras",
}

STATUS_RULES = [
    ("rejeitado",                  "Rejeitado",             "rejeitado"),
    ("cancelado",                  "Cancelado",             "rejeitado"),
    ("aguardando",                 "Congelado/Aguardando",  "congelado"),
    ("congelado",                  "Congelado/Aguardando",  "congelado"),
    ("on hold",                    "Congelado/Aguardando",  "congelado"),
    ("aprovacao do time de infra", "Aguard. Aprov. TI",     "aprovacao_ti"),
    ("aprovacao",                  "Aguard. Aprovacao",     "aprovacao"),
    ("t01",                        "Triagem",               "triagem"),
    ("t02",                        "Triagem",               "triagem"),
    ("triagem",                    "Triagem",               "triagem"),
    ("t04",                        "Em Atendimento TI",     "em_atendimento"),
    ("t03",                        "Em Atendimento TI",     "em_atendimento"),
    ("atendimento infra",          "Em Atendimento TI",     "em_atendimento"),
    ("atendimento",                "Em Atendimento TI",     "em_atendimento"),
    ("conferir entrega",           "Conferencia Entrega",   "quase_fechado"),
    ("comunicar entrega",          "Comunicacao Entrega",   "quase_fechado"),
    ("solicitar entrega",          "Solicitar Entrega",     "quase_fechado"),
    ("criacao de acessos",         "Criacao de Acessos",    "participante"),
    ("exclusao de acessos",        "Exclusao de Acessos",   "participante"),
    ("cancelar acessos",           "Cancelar Acessos",      "participante"),
    ("criar acesso",               "Criar Acesso",          "participante"),
    ("criar / alterar",            "Criar/Alterar Usuario", "participante"),
    ("devolucao de equipamento",   "Devolucao Equip.",      "participante"),
    ("processo demissional",       "Processo Demissional",  "participante"),
    ("processo de admissao",       "Processo de Admissao",  "participante"),
    ("pendente",                   "Pendente",              "pendente"),
]

GRUPO_CORES = {
    "em_atendimento": "#22c55e",
    "triagem":        "#3b82f6",
    "aprovacao_ti":   "#ec4899",
    "aprovacao":      "#f59e0b",
    "quase_fechado":  "#06b6d4",
    "participante":   "#8b5cf6",
    "congelado":      "#64748b",
    "pendente":       "#f97316",
    "rejeitado":      "#ef4444",
    "desconhecido":   "#374151",
}

def mapear_status(task_name):
    t = (task_name or "").lower()
    for frag, status, grupo in STATUS_RULES:
        if frag in t:
            return status, grupo
    if task_name:
        return task_name[:30], "em_atendimento"
    return "Desconhecido", "desconhecido"

# ─────────────────────────────────────────────────────────────────────────────
# COLETA
# ─────────────────────────────────────────────────────────────────────────────
def coletar():
    if not ZEEV_TOKEN:
        print("[ERRO] ZEEV_TOKEN nao configurado no .env")
        sys.exit(1)

    print(f"\n{'='*60}")
    print(f"  COLETANDO CHAMADOS ATIVOS — {datetime.now().strftime('%d/%m/%Y %H:%M')}")
    print(f"{'='*60}")

    todos = {}
    for fid, fname in FLOWS.items():
        for page in range(1, 20):
            try:
                r = requests.get(
                    f"{ZEEV_URL}/api/2/assignments",
                    headers=HEADERS,
                    params={"flowId": fid, "recordsPerPage": 100, "pageNumber": page},
                    timeout=30,
                )
                r.raise_for_status()
                d = r.json()
                items = d if isinstance(d, list) else d.get("data", d.get("items", []))
                if not items:
                    break
                for item in items:
                    aid = str(item.get("id", ""))
                    if aid:
                        todos[aid] = item
                if len(items) < 100:
                    break
            except Exception as e:
                print(f"  [AVISO] Flow {fid} pag {page}: {e}")
                break
            time.sleep(0.1)
        cnt = sum(1 for v in todos.values() if (v.get("flow") or {}).get("id") == fid)
        if cnt:
            print(f"  Flow {fid} — {fname}: {cnt} ativos")

    print(f"\n  Total geral: {len(todos)} assignments ativos\n")
    return todos

# ─────────────────────────────────────────────────────────────────────────────
# SNAPSHOT
# ─────────────────────────────────────────────────────────────────────────────
def montar_detalhes(asgns):
    detalhes = {}
    hoje = date.today()
    for aid, it in asgns.items():
        start = (it.get("startDateTime") or "")[:10]
        fid   = (it.get("flow") or {}).get("id", 0)
        inst  = (it.get("instance") or {}).get("id", "")
        try:
            dias = (hoje - date.fromisoformat(start)).days if start else 0
        except Exception:
            dias = 0
        task   = it.get("taskName", "") or ""
        status, grupo = mapear_status(task)
        detalhes[aid] = {
            "flow":      fid,
            "flow_nome": FLOWS.get(fid, f"Flow {fid}"),
            "task":      task[:60],
            "status":    status,
            "grupo":     grupo,
            "start":     start,
            "dias":      dias,
            "inst":      str(inst),
        }
    return detalhes

def salvar_snapshot(asgns, turno, hoje_str):
    detalhes = montar_detalhes(asgns)
    ids      = list(asgns.keys())
    snap = {
        "saved_at": datetime.now().isoformat(),
        "turno":    turno,
        "ids":      ids,
        "detalhes": detalhes,
    }
    path = DIR / "dados" / "snapshots" / f"{hoje_str}_{turno}.json"
    path.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[SNAPSHOT] Salvo -> {path.name}  ({len(ids)} chamados)")
    return snap, path

def carregar_snapshot(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))

# ─────────────────────────────────────────────────────────────────────────────
# COMPARATIVO
# ─────────────────────────────────────────────────────────────────────────────
def comparar(snap_base, snap_atual):
    ids_base   = set(snap_base["ids"])
    ids_atual  = set(snap_atual["ids"])
    det_base   = snap_base["detalhes"]
    det_atual  = snap_atual["detalhes"]

    fechados = sorted(ids_base - ids_atual)    # estavam, sumiram → resolvidos
    novos    = sorted(ids_atual - ids_base)    # nao estavam, apareceram → novos
    comuns   = ids_base & ids_atual

    mudancas = []
    permaneceram = []
    for aid in comuns:
        b = det_base.get(aid, {})
        a = det_atual.get(aid, {})
        if b.get("task") != a.get("task"):
            mudancas.append({
                "id":         aid,
                "flow_nome":  a.get("flow_nome", b.get("flow_nome", "")),
                "task_antes": b.get("task", ""),
                "task_depois":a.get("task", ""),
                "grupo_antes":b.get("grupo", "desconhecido"),
                "grupo_depois":a.get("grupo", "desconhecido"),
                "dias":       a.get("dias", 0),
                "inst":       a.get("inst", b.get("inst", "")),
            })
        else:
            permaneceram.append(aid)

    # Chamados críticos (mais de 30 dias sem resolver)
    criticos = [
        {"id": aid, **det_atual[aid]}
        for aid in ids_atual
        if det_atual.get(aid, {}).get("dias", 0) > 30
    ]
    criticos.sort(key=lambda x: x["dias"], reverse=True)

    return {
        "fechados":    [{"id": aid, **det_base.get(aid, {})} for aid in fechados],
        "novos":       [{"id": aid, **det_atual.get(aid, {})} for aid in novos],
        "mudancas":    mudancas,
        "permaneceram":len(permaneceram),
        "criticos":    criticos[:20],
        "total_base":  len(ids_base),
        "total_atual": len(ids_atual),
        "delta":       len(ids_atual) - len(ids_base),
    }

# ─────────────────────────────────────────────────────────────────────────────
# HTML
# ─────────────────────────────────────────────────────────────────────────────
def link_zeev(inst_id):
    if inst_id:
        return f"https://raizeducacao.zeev.it/instance/{inst_id}"
    return "#"

def badge_grupo(grupo, texto=None):
    cor = GRUPO_CORES.get(grupo, "#374151")
    label = texto or grupo.replace("_", " ").title()
    return f'<span style="background:{cor};color:#fff;padding:2px 8px;border-radius:4px;font-size:11px;font-weight:600">{label}</span>'

def urgencia_badge(dias):
    if dias > 90:  return '<span style="background:#ef4444;color:#fff;padding:2px 7px;border-radius:4px;font-size:11px">CRÍTICO</span>'
    if dias > 30:  return '<span style="background:#f97316;color:#fff;padding:2px 7px;border-radius:4px;font-size:11px">ALTO</span>'
    if dias > 7:   return '<span style="background:#f59e0b;color:#fff;padding:2px 7px;border-radius:4px;font-size:11px">MÉDIO</span>'
    return           '<span style="background:#22c55e;color:#fff;padding:2px 7px;border-radius:4px;font-size:11px">BAIXO</span>'

def card_chamado(item, cor_borda="#334155"):
    inst   = item.get("inst", "")
    dias   = item.get("dias", 0)
    task   = item.get("task", "-")
    grupo  = item.get("grupo", "desconhecido")
    flow   = item.get("flow_nome", f"Flow {item.get('flow','')}")
    start  = item.get("start", "-")
    aid    = item.get("id", "")
    url    = link_zeev(inst)
    return f"""
    <div style="border-left:4px solid {cor_borda};background:#1e293b;border-radius:6px;padding:10px 14px;margin:6px 0;font-size:13px">
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px">
        <div>
          <a href="{url}" target="_blank" style="color:#94a3b8;font-size:11px;text-decoration:none">#{aid}</a>
          <span style="color:#e2e8f0;margin-left:8px;font-weight:500">{flow}</span>
          {badge_grupo(grupo, task[:45])}
        </div>
        <div style="display:flex;gap:6px;align-items:center">
          {urgencia_badge(dias)}
          <span style="color:#64748b;font-size:11px">{dias}d — aberto {start}</span>
        </div>
      </div>
    </div>"""

def gerar_html(snap_base, snap_atual, comp, data_str):
    hora_base  = snap_base["saved_at"][11:16]
    hora_atual = snap_atual["saved_at"][11:16]
    turno_base  = snap_base.get("turno", "anterior")
    turno_atual = snap_atual.get("turno", "atual")
    delta_sinal = f"+{comp['delta']}" if comp['delta'] > 0 else str(comp['delta'])
    delta_cor   = "#ef4444" if comp['delta'] > 0 else "#22c55e" if comp['delta'] < 0 else "#94a3b8"

    # Cards de resumo
    cards_resumo = f"""
    <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:16px;margin:20px 0">
      <div style="background:#1e293b;border-radius:10px;padding:16px;text-align:center">
        <div style="font-size:28px;font-weight:700;color:#94a3b8">{comp['total_base']}</div>
        <div style="font-size:12px;color:#64748b;margin-top:4px">Início ({turno_base} {hora_base})</div>
      </div>
      <div style="background:#1e293b;border-radius:10px;padding:16px;text-align:center">
        <div style="font-size:28px;font-weight:700;color:#e2e8f0">{comp['total_atual']}</div>
        <div style="font-size:12px;color:#64748b;margin-top:4px">Fim ({turno_atual} {hora_atual})</div>
      </div>
      <div style="background:#1e293b;border-radius:10px;padding:16px;text-align:center">
        <div style="font-size:28px;font-weight:700;color:{delta_cor}">{delta_sinal}</div>
        <div style="font-size:12px;color:#64748b;margin-top:4px">Variação líquida</div>
      </div>
      <div style="background:#1e293b;border-radius:10px;padding:16px;text-align:center">
        <div style="font-size:28px;font-weight:700;color:#22c55e">{len(comp['fechados'])}</div>
        <div style="font-size:12px;color:#64748b;margin-top:4px">Resolvidos / Fechados</div>
      </div>
      <div style="background:#1e293b;border-radius:10px;padding:16px;text-align:center">
        <div style="font-size:28px;font-weight:700;color:#3b82f6">{len(comp['novos'])}</div>
        <div style="font-size:12px;color:#64748b;margin-top:4px">Novos Abertos</div>
      </div>
      <div style="background:#1e293b;border-radius:10px;padding:16px;text-align:center">
        <div style="font-size:28px;font-weight:700;color:#f59e0b">{len(comp['mudancas'])}</div>
        <div style="font-size:12px;color:#64748b;margin-top:4px">Mudanças de Etapa</div>
      </div>
      <div style="background:#1e293b;border-radius:10px;padding:16px;text-align:center">
        <div style="font-size:28px;font-weight:700;color:#ef4444">{len(comp['criticos'])}</div>
        <div style="font-size:12px;color:#64748b;margin-top:4px">Críticos (&gt;30 dias)</div>
      </div>
      <div style="background:#1e293b;border-radius:10px;padding:16px;text-align:center">
        <div style="font-size:28px;font-weight:700;color:#64748b">{comp['permaneceram']}</div>
        <div style="font-size:12px;color:#64748b;margin-top:4px">Sem Movimentação</div>
      </div>
    </div>"""

    # Seção fechados
    html_fechados = ""
    if comp["fechados"]:
        itens = "".join(card_chamado(i, "#22c55e") for i in comp["fechados"])
        html_fechados = f"""
        <div style="margin:30px 0">
          <h2 style="color:#22c55e;font-size:16px;margin-bottom:8px">
            ✅ Resolvidos / Fechados ({len(comp['fechados'])})
          </h2>
          <p style="color:#64748b;font-size:12px;margin-bottom:12px">
            Chamados que estavam ativos no snapshot anterior e foram concluídos durante o dia.
          </p>
          {itens}
        </div>"""
    else:
        html_fechados = """
        <div style="margin:30px 0">
          <h2 style="color:#22c55e;font-size:16px;margin-bottom:8px">✅ Resolvidos / Fechados (0)</h2>
          <p style="color:#64748b;font-size:12px">Nenhum chamado foi resolvido neste período.</p>
        </div>"""

    # Seção novos
    html_novos = ""
    if comp["novos"]:
        itens = "".join(card_chamado(i, "#3b82f6") for i in comp["novos"])
        html_novos = f"""
        <div style="margin:30px 0">
          <h2 style="color:#3b82f6;font-size:16px;margin-bottom:8px">
            🆕 Novos Chamados Abertos ({len(comp['novos'])})
          </h2>
          <p style="color:#64748b;font-size:12px;margin-bottom:12px">
            Chamados que não existiam no snapshot anterior e apareceram neste período.
          </p>
          {itens}
        </div>"""
    else:
        html_novos = """
        <div style="margin:30px 0">
          <h2 style="color:#3b82f6;font-size:16px;margin-bottom:8px">🆕 Novos Chamados Abertos (0)</h2>
          <p style="color:#64748b;font-size:12px">Nenhum chamado novo entrou neste período.</p>
        </div>"""

    # Seção mudanças
    html_mudancas = ""
    if comp["mudancas"]:
        rows = ""
        for m in comp["mudancas"]:
            inst = m.get("inst", "")
            url  = link_zeev(inst)
            rows += f"""
            <div style="border-left:4px solid #f59e0b;background:#1e293b;border-radius:6px;padding:10px 14px;margin:6px 0;font-size:13px">
              <div style="display:flex;justify-content:space-between;align-items:flex-start;flex-wrap:wrap;gap:6px">
                <div>
                  <a href="{url}" target="_blank" style="color:#94a3b8;font-size:11px;text-decoration:none">#{m['id']}</a>
                  <span style="color:#e2e8f0;margin-left:8px;font-weight:500">{m['flow_nome']}</span>
                  <span style="color:#64748b;margin-left:6px;font-size:11px">{m['dias']}d aberto</span>
                </div>
                <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
                  {badge_grupo(m['grupo_antes'], m['task_antes'][:35])}
                  <span style="color:#f59e0b;font-size:14px">→</span>
                  {badge_grupo(m['grupo_depois'], m['task_depois'][:35])}
                </div>
              </div>
            </div>"""
        html_mudancas = f"""
        <div style="margin:30px 0">
          <h2 style="color:#f59e0b;font-size:16px;margin-bottom:8px">
            🔄 Mudanças de Etapa ({len(comp['mudancas'])})
          </h2>
          <p style="color:#64748b;font-size:12px;margin-bottom:12px">
            Chamados que avançaram ou mudaram de fila durante o período.
          </p>
          {rows}
        </div>"""
    else:
        html_mudancas = """
        <div style="margin:30px 0">
          <h2 style="color:#f59e0b;font-size:16px;margin-bottom:8px">🔄 Mudanças de Etapa (0)</h2>
          <p style="color:#64748b;font-size:12px">Nenhum chamado mudou de etapa neste período.</p>
        </div>"""

    # Seção críticos
    html_criticos = ""
    if comp["criticos"]:
        itens = "".join(card_chamado(i, "#ef4444") for i in comp["criticos"])
        html_criticos = f"""
        <div style="margin:30px 0">
          <h2 style="color:#ef4444;font-size:16px;margin-bottom:8px">
            🔴 Backlog Crítico — Mais de 30 dias sem resolução ({len(comp['criticos'])})
          </h2>
          <p style="color:#64748b;font-size:12px;margin-bottom:12px">
            Chamados com maior tempo em aberto. Precisam de atenção prioritária.
          </p>
          {itens}
        </div>"""

    # Distribuição por flow no snapshot atual
    from collections import Counter
    flow_cnt = Counter()
    for det in snap_atual.get("detalhes", {}).values():
        flow_cnt[det.get("flow_nome", "?")] += 1

    rows_flows = ""
    for fname, cnt in flow_cnt.most_common():
        pct = round(cnt / comp["total_atual"] * 100) if comp["total_atual"] else 0
        rows_flows += f"""
        <div style="display:flex;justify-content:space-between;align-items:center;padding:6px 0;border-bottom:1px solid #1e293b">
          <span style="color:#cbd5e1;font-size:13px">{fname}</span>
          <div style="display:flex;align-items:center;gap:10px">
            <div style="width:120px;background:#0f172a;border-radius:4px;height:8px">
              <div style="width:{pct}%;background:#3b82f6;border-radius:4px;height:8px"></div>
            </div>
            <span style="color:#94a3b8;font-size:12px;min-width:40px;text-align:right">{cnt} ({pct}%)</span>
          </div>
        </div>"""

    html_dist = f"""
    <div style="margin:30px 0">
      <h2 style="color:#e2e8f0;font-size:16px;margin-bottom:12px">📊 Distribuição por Flow (snapshot atual)</h2>
      <div style="background:#1e293b;border-radius:10px;padding:16px">
        {rows_flows}
      </div>
    </div>"""

    return f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Comparativo Diário TI — {data_str}</title>
  <style>
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{ background: #0f172a; color: #e2e8f0; font-family: 'Segoe UI', system-ui, sans-serif; padding: 24px; }}
    a {{ color: #3b82f6; }}
    .container {{ max-width: 960px; margin: 0 auto; }}
    .section-divider {{ border: none; border-top: 1px solid #1e293b; margin: 20px 0; }}
  </style>
</head>
<body>
<div class="container">

  <div style="margin-bottom:24px">
    <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap">
      <div style="background:#3b82f6;color:#fff;padding:6px 14px;border-radius:6px;font-size:12px;font-weight:600">
        COMPARATIVO DIÁRIO
      </div>
      <h1 style="font-size:22px;font-weight:700;color:#f8fafc">
        TI Infraestrutura — {datetime.strptime(data_str, '%Y-%m-%d').strftime('%d/%m/%Y')}
      </h1>
    </div>
    <p style="color:#64748b;font-size:13px;margin-top:8px">
      Snapshot <strong style="color:#94a3b8">{turno_base}</strong> ({hora_base})
      → Snapshot <strong style="color:#94a3b8">{turno_atual}</strong> ({hora_atual})
      &nbsp;·&nbsp; Gerado em {datetime.now().strftime('%d/%m/%Y %H:%M')}
    </p>
  </div>

  {cards_resumo}

  <hr class="section-divider">
  {html_fechados}

  <hr class="section-divider">
  {html_novos}

  <hr class="section-divider">
  {html_mudancas}

  <hr class="section-divider">
  {html_criticos}

  <hr class="section-divider">
  {html_dist}

  <div style="margin-top:30px;padding:12px;background:#1e293b;border-radius:8px;font-size:11px;color:#475569;text-align:center">
    Raiz Educação — TI Infraestrutura &nbsp;·&nbsp;
    Snapshots: <code>{turno_base}_{data_str}</code> vs <code>{turno_atual}_{data_str}</code>
  </div>

</div>
</body>
</html>"""

# ─────────────────────────────────────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="Comparativo diário de chamados Zeev")
    parser.add_argument("--turno", choices=["manha", "tarde"], default="tarde",
                        help="Turno do snapshot: manha (só coleta) ou tarde (coleta + compara)")
    parser.add_argument("--comparar", nargs=2, metavar=("BASE", "ATUAL"),
                        help="Compara dois arquivos .json de snapshot diretamente")
    args = parser.parse_args()

    hoje_str = date.today().strftime("%Y-%m-%d")
    snap_dir = DIR / "dados" / "snapshots"

    # ── Modo: comparar dois arquivos explícitos ────────────────────────────
    if args.comparar:
        path_base, path_atual = args.comparar
        snap_base  = carregar_snapshot(path_base)
        snap_atual = carregar_snapshot(path_atual)
        comp = comparar(snap_base, snap_atual)
        data_str = snap_atual["saved_at"][:10]
        html = gerar_html(snap_base, snap_atual, comp, data_str)
        out = DIR / "relatorios" / f"comparativo_{data_str}.html"
        out.write_text(html, encoding="utf-8")
        print(f"\n[OK] Relatorio gerado -> {out}")
        return

    # ── Coleta snapshot atual ──────────────────────────────────────────────
    asgns = coletar()
    snap_atual, path_atual = salvar_snapshot(asgns, args.turno, hoje_str)

    if args.turno == "manha":
        print("\n[OK] Snapshot matinal salvo. Rode com --turno tarde no fim do dia para o comparativo.")
        return

    # ── turno tarde: encontrar snapshot base para comparar ─────────────────
    snap_base = None

    # Tenta o snapshot da manhã do mesmo dia
    path_manha = snap_dir / f"{hoje_str}_manha.json"
    if path_manha.exists():
        snap_base = carregar_snapshot(path_manha)
        print(f"[COMPARATIVO] Base: snapshot manha ({path_manha.name})")
    else:
        # Fallback: último snapshot disponível (qualquer data)
        todos_snaps = sorted(snap_dir.glob("*.json"))
        # Excluir o que acabamos de salvar
        todos_snaps = [p for p in todos_snaps if p != path_atual]
        if todos_snaps:
            snap_base = carregar_snapshot(todos_snaps[-1])
            print(f"[COMPARATIVO] Base: snapshot anterior ({todos_snaps[-1].name})")
        else:
            print("\n[AVISO] Nenhum snapshot anterior encontrado. Rode --turno manha pela manha.")
            print("        Relatorio comparativo nao gerado (sem base de comparacao).")
            return

    # ── Comparar e gerar HTML ──────────────────────────────────────────────
    comp = comparar(snap_base, snap_atual)
    html = gerar_html(snap_base, snap_atual, comp, hoje_str)
    out  = DIR / "relatorios" / f"comparativo_{hoje_str}.html"
    out.write_text(html, encoding="utf-8")

    print(f"\n{'='*60}")
    print(f"  RESULTADO DO DIA - {datetime.now().strftime('%d/%m/%Y')}")
    print(f"{'='*60}")
    print(f"  Inicio:        {comp['total_base']} chamados ativos")
    print(f"  Fim:           {comp['total_atual']} chamados ativos")
    delta_str = f"+{comp['delta']}" if comp['delta'] >= 0 else str(comp['delta'])
    print(f"  Variacao:      {delta_str}")
    print(f"  [OK] Resolvidos: {len(comp['fechados'])}")
    print(f"  [+]  Novos:      {len(comp['novos'])}")
    print(f"  [~]  Mudancas:   {len(comp['mudancas'])}")
    print(f"  [!]  Criticos:   {len(comp['criticos'])} (>30 dias)")
    print(f"\n  [>>] Relatorio -> {out}")
    print(f"{'='*60}\n")

if __name__ == "__main__":
    main()
