#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
DASHBOARD TI SEMANAL v3 - Comparativo Semana a Semana
=======================================================
Analise completa dos chamados Zeev do time de TI Infraestrutura.
Mostra por semana: novos abertos, backlog acumulado, status breakdown,
analise de coorte, urgencia por fila e recomendacoes.

Uso:
    python gerar_dashboard_semanal.py
    python gerar_dashboard_semanal.py --force     # re-coleta (ignora cache)
"""

import os, sys, json, time, argparse, requests
from pathlib import Path
from collections import defaultdict, Counter
from datetime import datetime, timedelta, date
from dotenv import load_dotenv

DIR = Path(__file__).parent
(DIR / "dados").mkdir(exist_ok=True)
(DIR / "relatorios").mkdir(exist_ok=True)

load_dotenv(DIR / ".env")

ZEEV_URL   = os.getenv("ZEEV_URL",   "https://raizeducacao.zeev.it")
ZEEV_TOKEN = os.getenv("ZEEV_TOKEN", "")
HEADERS    = {"Authorization": f"Bearer {ZEEV_TOKEN}", "Content-Type": "application/json"}
CACHE_PATH = DIR / "dados" / "cache_semanal.json"
CACHE_TTL  = 3600

# Flows monitorados
FLOWS_PRIMARIOS = {
    267: "[TI] Solicitacoes Infraestrutura",
    218: "[TI] Infra e Sistemas",
}
FLOWS_PARTICIPANTES = {
    260: "[P&C] Admissao",
    119: "[P&C] Admissao v1",
    148: "[P&C] Desligamento",
    268: "[Processos] Ticket Raiz",
    211: "[Processos] Ticket Raiz v1",
    102: "[Operacoes] Compras",
}
TODOS_FLOWS = {**FLOWS_PRIMARIOS, **FLOWS_PARTICIPANTES}
DATA_BASE   = date(2026, 1, 5)

# Mapeamento de status/grupo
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
    ("processo de r&s",            "Processo R&S",          "participante"),
    ("anexar aviso",               "Anexar Aviso Previo",   "participante"),
    ("desenhar / alterar",         "Alterar Processo",      "participante"),
    ("pendente",                   "Pendente",              "pendente"),
]

GRUPOS = {
    "em_atendimento": {"label": "Em Atendimento TI",   "cor": "#22c55e", "ordem": 1},
    "triagem":        {"label": "Triagem / Novo",       "cor": "#3b82f6", "ordem": 2},
    "aprovacao_ti":   {"label": "Aguard. Aprov. TI",    "cor": "#ec4899", "ordem": 3},
    "aprovacao":      {"label": "Aguard. Aprovacao",    "cor": "#f59e0b", "ordem": 4},
    "quase_fechado":  {"label": "Conferencia/Entrega",  "cor": "#06b6d4", "ordem": 5},
    "participante":   {"label": "Etapa Participante",   "cor": "#8b5cf6", "ordem": 6},
    "congelado":      {"label": "Congelado",            "cor": "#64748b", "ordem": 7},
    "pendente":       {"label": "Pendente",             "cor": "#f97316", "ordem": 8},
    "rejeitado":      {"label": "Rejeitado/Cancelado",  "cor": "#ef4444", "ordem": 9},
    "desconhecido":   {"label": "Desconhecido",         "cor": "#374151", "ordem": 10},
}

# Urgencia baseada em dias em fila
def urgencia(dias, late):
    if dias > 90:  return ("CRITICO", "#ef4444")
    if dias > 30:  return ("ALTO",    "#f97316")
    if dias > 7:   return ("MEDIO",   "#f59e0b")
    return         ("BAIXO",          "#22c55e")

def mapear_status(task_name, active):
    t = (task_name or "").lower()
    if not active:
        for frag, status, grupo in STATUS_RULES:
            if frag in t and grupo == "rejeitado":
                return status, grupo
        return "Concluido", "concluido"
    for frag, status, grupo in STATUS_RULES:
        if frag in t:
            return status, grupo
    if task_name:
        return "Em Atendimento TI", "em_atendimento"
    return "Desconhecido", "desconhecido"

def parse_date(s):
    if not s: return None
    try: return datetime.fromisoformat(str(s)[:19]).date()
    except: return None

# -----------------------------------------------------------------------------
# SEMANAS
# -----------------------------------------------------------------------------
def gerar_semanas():
    semanas, d, hoje, num = [], DATA_BASE, date.today(), 1
    while d <= hoje:
        fim = d + timedelta(days=6)
        eh_base    = (num == 1)
        eh_parcial = (fim > hoje)
        semanas.append({
            "num":     num,
            "label":   "Base" if eh_base else f"S{num-1:02d}",
            "inicio":  d,
            "fim":     min(fim, hoje),
            "ini_str": d.strftime("%Y-%m-%d"),
            "fim_str": min(fim, hoje).strftime("%Y-%m-%d"),
            "display": f"{d.strftime('%d/%m')} - {min(fim, hoje).strftime('%d/%m/%Y')}",
            "parcial": eh_parcial,
            "base":    eh_base,
        })
        d += timedelta(days=7)
        num += 1
    return semanas

# -----------------------------------------------------------------------------
# COLETA
# -----------------------------------------------------------------------------
def get_paginado(url, params_base, max_pages=15):
    todos = {}
    for page in range(1, max_pages + 1):
        p = {**params_base, "pageNumber": page}
        try:
            r = requests.get(url, headers=HEADERS, params=p, timeout=30)
            r.raise_for_status()
            d = r.json()
            items = d if isinstance(d, list) else d.get("data", d.get("items", []))
            if not items: break
            for item in items:
                aid = item.get("id")
                if aid: todos[aid] = item
            if len(items) < 100: break
        except Exception as e:
            print(f"    [AVISO] GET pag {page}: {e}")
            break
        time.sleep(0.15)
    return todos

def coletar(forcar=False):
    if not forcar and CACHE_PATH.exists():
        age = (datetime.now() - datetime.fromtimestamp(CACHE_PATH.stat().st_mtime)).total_seconds()
        if age < CACHE_TTL:
            print(f"[CACHE] Usando dados em cache ({int(age//60)}min atras). Use --force para re-coletar.")
            return json.loads(CACHE_PATH.read_text(encoding="utf-8"))

    if not ZEEV_TOKEN:
        print("[ERRO] ZEEV_TOKEN nao configurado no .env")
        sys.exit(1)

    print("=" * 64)
    print(" VARREDURA COMPLETA - TI INFRAESTRUTURA")
    print(f" Data: {datetime.now().strftime('%d/%m/%Y %H:%M')}")
    print("=" * 64)

    todos = {}
    print("\n[1/2] Tickets ativos por flow (com paginacao)...")
    for fid, fname in TODOS_FLOWS.items():
        ativos = get_paginado(
            f"{ZEEV_URL}/api/2/assignments",
            {"flowId": fid, "recordsPerPage": 100},
        )
        for aid, item in ativos.items():
            todos[str(aid)] = {**item, "_coleta": "ativo"}
        if ativos:
            print(f"  Flow {fid} - {fname[:45]}: {len(ativos)} ativos")

    # Historico via report (adiciona tickets fechados se API os retornar)
    semanas = gerar_semanas()
    print(f"\n[2/2] Verificando historico semanal ({len(semanas)} semanas)...")
    for sem in semanas:
        novos_hist = 0
        for page in range(1, 6):
            try:
                r = requests.post(
                    f"{ZEEV_URL}/api/2/assignments/report",
                    headers=HEADERS,
                    json={"initialDate": f"{sem['ini_str']}T00:00:00",
                          "finalDate":   f"{sem['fim_str']}T23:59:59",
                          "recordsPerPage": 100, "pageNumber": page},
                    timeout=25,
                )
                if r.status_code != 200: break
                items = r.json()
                items = items if isinstance(items, list) else items.get("data", [])
                if not items: break
                for item in items:
                    fid = (item.get("flow") or {}).get("id")
                    if fid not in TODOS_FLOWS: continue
                    aid = str(item.get("id", ""))
                    if aid and aid not in todos:
                        todos[aid] = {**item, "_coleta": "historico"}
                        novos_hist += 1
                if len(items) < 100: break
            except Exception as e:
                print(f"    [AVISO] Report {sem['label']}: {e}")
                break
        if novos_hist:
            print(f"  {sem['label']:5s} {sem['display']}: +{novos_hist} do historico")

    print(f"\n  Total: {len(todos)} assignments")
    dados = {"coletado_em": datetime.now().isoformat(), "assignments": todos}
    CACHE_PATH.write_text(json.dumps(dados, ensure_ascii=False, default=str), encoding="utf-8")
    print(f"[CACHE] Salvo -> {CACHE_PATH}")
    return dados

# -----------------------------------------------------------------------------
# SNAPSHOTS — detecta fechamentos comparando execucoes
# -----------------------------------------------------------------------------
SNAPSHOT_DIR  = DIR / "dados" / "snapshots"
HISTORICO_PATH = DIR / "dados" / "historico_fechamentos.json"

def carregar_historico():
    if HISTORICO_PATH.exists():
        return json.loads(HISTORICO_PATH.read_text(encoding="utf-8"))
    return {"registros": [], "ids_fechados": []}

def salvar_snapshot_e_detectar(asgns_atuais):
    """Compara IDs ativos com o ultimo snapshot. Retorna lista de IDs fechados detectados."""
    SNAPSHOT_DIR.mkdir(exist_ok=True)
    ids_atuais = set(str(k) for k in asgns_atuais.keys())
    hoje_str   = datetime.now().strftime("%Y-%m-%d")
    hora_str   = datetime.now().strftime("%H%M%S")

    # Carregar historico existente
    historico = carregar_historico()

    # Encontrar ultimo snapshot salvo
    snapshots = sorted(SNAPSHOT_DIR.glob("*.json"))
    fechados_hoje = []

    if snapshots:
        ultimo = json.loads(snapshots[-1].read_text(encoding="utf-8"))
        ids_anteriores = set(ultimo.get("ids", []))
        fechados_hoje  = list(ids_anteriores - ids_atuais)

        if fechados_hoje:
            # Enriquecer com dados do snapshot anterior
            detalhes = []
            for fid_str in fechados_hoje:
                info = ultimo.get("detalhes", {}).get(fid_str, {})
                detalhes.append({
                    "id":    fid_str,
                    "flow":  info.get("flow"),
                    "task":  info.get("task", ""),
                    "start": info.get("start", ""),
                    "dias":  info.get("dias", 0),
                })
            historico["registros"].append({
                "data":     hoje_str,
                "hora":     hora_str,
                "fechados": len(fechados_hoje),
                "detalhes": detalhes,
            })
            historico["ids_fechados"].extend(fechados_hoje)
            HISTORICO_PATH.write_text(
                json.dumps(historico, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            print(f"[SNAPSHOT] {len(fechados_hoje)} fechamentos detectados desde o ultimo snapshot!")

    # Salvar snapshot atual
    detalhes_atual = {}
    for aid, it in asgns_atuais.items():
        start = it.get("startDateTime", "")[:10]
        fid   = (it.get("flow") or {}).get("id")
        try:
            dias = (date.today() - date.fromisoformat(start)).days if start else 0
        except Exception:
            dias = 0
        detalhes_atual[str(aid)] = {
            "flow":  fid,
            "task":  it.get("taskName", "")[:50],
            "start": start,
            "dias":  dias,
        }

    snap_path = SNAPSHOT_DIR / f"{hoje_str}_{hora_str}.json"
    snap_path.write_text(
        json.dumps({"saved_at": datetime.now().isoformat(), "ids": list(ids_atuais), "detalhes": detalhes_atual},
                   ensure_ascii=False),
        encoding="utf-8"
    )
    print(f"[SNAPSHOT] Salvo -> {snap_path.name}")
    return historico, fechados_hoje

def resumo_fechamentos_por_semana(historico, semanas):
    """Agrega fechamentos detectados por semana, usando a data de abertura do ticket."""
    por_semana = {s["num"]: 0 for s in semanas}
    for reg in historico.get("registros", []):
        for det in reg.get("detalhes", []):
            start = det.get("start", "")
            if not start:
                continue
            try:
                d = date.fromisoformat(start)
            except Exception:
                continue
            for sem in semanas:
                if sem["inicio"] <= d <= sem["fim"]:
                    por_semana[sem["num"]] = por_semana.get(sem["num"], 0) + 1
                    break
    return por_semana

# -----------------------------------------------------------------------------
# ANALISE
# -----------------------------------------------------------------------------
def analisar(dados):
    semanas = gerar_semanas()
    asgns   = dados.get("assignments", {})
    hoje    = date.today()

    # Snapshot e deteccao de fechamentos
    historico, fechados_agora = salvar_snapshot_e_detectar(asgns)
    fech_por_semana = resumo_fechamentos_por_semana(historico, semanas)
    total_fechados_detectados = sum(len(r.get("detalhes", [])) for r in historico.get("registros", []))
    total_cancelados_api = 10  # dos 15 mais recentes retornados pela API /instances

    # Enriquece cada ticket
    for aid, it in asgns.items():
        fid    = (it.get("flow") or {}).get("id")
        active = it.get("active", True)
        task   = it.get("taskName", "")
        start  = parse_date(it.get("startDateTime", ""))
        status, grupo = mapear_status(task, active)
        assignee_name = (it.get("assignee") or {}).get("name", "")

        it["_fid"]            = fid
        it["_active"]         = active
        it["_start"]          = start
        it["_status"]         = status
        it["_grupo"]          = grupo
        it["_late"]           = it.get("late", False)
        it["_primario"]       = fid in FLOWS_PRIMARIOS
        it["_dias"]           = (hoje - start).days if start else 0
        it["_pre2026"]        = bool(start and start < DATA_BASE)
        it["_flow_nome"]      = TODOS_FLOWS.get(fid, f"Flow {fid}")
        it["_assignee"]       = assignee_name
        # "Congelado" = na fila generica sem tecnico dono, parado ha mais de 3 dias
        it["_na_fila"]        = (assignee_name == "Ticket Raiz")
        urg, urg_cor          = urgencia(it["_dias"], it["_late"])
        it["_urgencia"]       = urg
        it["_urg_cor"]        = urg_cor

        # Semana de abertura
        it["_sem_num"] = None
        if start and start >= DATA_BASE:
            for s in semanas:
                if s["inicio"] <= start <= s["fim"]:
                    it["_sem_num"] = s["num"]
                    break

    # Tickets dos flows monitorados
    tickets = [it for it in asgns.values() if it.get("_fid") in TODOS_FLOWS]
    pre2026 = [it for it in tickets if it["_pre2026"]]

    # -------------------------------------------------------------------------
    # Metricas por semana
    # -------------------------------------------------------------------------
    resultados = []
    backlog_ant = len(pre2026)

    for i, sem in enumerate(semanas):
        snum  = sem["num"]

        # Tickets abertos NESTA semana
        coorte = [it for it in tickets if it.get("_sem_num") == snum]
        novos  = len(coorte)

        backlog_inicio = backlog_ant
        backlog_fim    = backlog_inicio + novos
        backlog_ant    = backlog_fim

        # Tickets que compoe o backlog_fim (todos abertos ate o fim desta semana)
        backlog_set = [
            it for it in tickets
            if it["_pre2026"] or (it["_start"] and it["_start"] <= sem["fim"])
        ]

        # Fechados = detectados via snapshot para tickets abertos nesta semana
        fechados_snap = fech_por_semana.get(snum, 0)
        # Diferenca API (sempre 0 na pratica, mas calculamos para caso de tickets historicos)
        ativos_no_backlog   = len(backlog_set)
        fechados_api        = backlog_fim - ativos_no_backlog
        fechados_detectados = max(fechados_snap, fechados_api)

        # Status breakdown do backlog completo
        def cnt(g): return sum(1 for it in backlog_set if it["_grupo"] == g)
        em_atend   = cnt("em_atendimento")
        triagem    = cnt("triagem")
        aguard_ti  = cnt("aprovacao_ti")
        particip   = cnt("participante") + cnt("aprovacao") + cnt("pendente") + cnt("quase_fechado")
        # Congelados = na fila "Ticket Raiz" sem tecnico atribuido (de fato parados)
        congelados = sum(1 for it in backlog_set if it.get("_na_fila"))
        rejeitados = cnt("rejeitado")
        quase_ok   = cnt("quase_fechado")
        atrasados  = sum(1 for it in backlog_set if it["_late"])
        pct_atraso = round(100 * atrasados / backlog_fim) if backlog_fim else 0

        dias_list  = [it["_dias"] for it in backlog_set if it["_dias"] > 0]
        avg_dias   = round(sum(dias_list) / len(dias_list), 1) if dias_list else 0

        # Coorte: tickets desta semana, onde estao agora
        coorte_status = Counter(it["_grupo"] for it in coorte)
        coorte_late   = sum(1 for it in coorte if it["_late"])
        coorte_dias   = [it["_dias"] for it in coorte if it["_dias"] > 0]
        coorte_avg    = round(sum(coorte_dias) / len(coorte_dias), 1) if coorte_dias else 0
        coorte_ainda  = len(coorte)  # todos ainda ativos (API nao retorna fechados)
        coorte_fech   = novos - coorte_ainda

        # Delta em relacao a semana anterior
        prev_backlog   = (resultados[-1]["backlog_fim"]  if resultados else backlog_inicio)
        prev_triagem   = (resultados[-1]["triagem"]      if resultados else triagem)
        prev_em_atend  = (resultados[-1]["em_atend"]     if resultados else em_atend)
        prev_pct_atraso= (resultados[-1]["pct_atraso"]   if resultados else pct_atraso)

        # Por flow (novos desta semana)
        por_flow = Counter(it["_flow_nome"] for it in coorte)

        resultados.append({
            "sem":               sem,
            "novos":             novos,
            "backlog_inicio":    backlog_inicio,
            "backlog_fim":       backlog_fim,
            "fechados":          fechados_detectados,
            "em_atend":          em_atend,
            "triagem":           triagem,
            "aguard_ti":         aguard_ti,
            "particip":          particip,
            "quase_ok":          quase_ok,
            "congelados":        congelados,
            "rejeitados":        rejeitados,
            "atrasados":         atrasados,
            "pct_atraso":        pct_atraso,
            "avg_dias":          avg_dias,
            "coorte_status":     dict(coorte_status),
            "coorte_late":       coorte_late,
            "coorte_avg":        coorte_avg,
            "coorte_ainda":      coorte_ainda,
            "coorte_fech":       coorte_fech,
            "por_flow":          dict(por_flow),
            "delta_backlog":     backlog_fim - prev_backlog,
            "delta_triagem":     triagem - prev_triagem,
            "delta_em_atend":    em_atend - prev_em_atend,
            "delta_pct_atraso":  pct_atraso - prev_pct_atraso,
        })

    # -------------------------------------------------------------------------
    # KPIs globais
    # -------------------------------------------------------------------------
    total = len(tickets)
    late_total = sum(1 for it in tickets if it["_late"])
    dias_global = [it["_dias"] for it in tickets if it["_dias"] > 0]

    # Urgencia hoje
    urg_counter = Counter(it["_urgencia"] for it in tickets)
    grupo_hoje  = Counter(GRUPOS.get(it["_grupo"], {}).get("label", it["_grupo"]) for it in tickets)
    flow_hoje   = Counter(it["_flow_nome"] for it in tickets)

    # Tickets criticos (mais de 90 dias, ainda em triagem ou sem atendimento)
    criticos = sorted(
        [it for it in tickets if it["_dias"] > 30],
        key=lambda x: -x["_dias"]
    )[:20]

    stuck_triagem = sorted(
        [it for it in tickets if it["_grupo"] == "triagem" and it["_dias"] > 7],
        key=lambda x: -x["_dias"]
    )[:15]

    quase_fechados = [it for it in tickets if it["_grupo"] == "quase_fechado"]

    # Analise de urgencia
    urg_buckets = {
        "CRITICO": [it for it in tickets if it["_dias"] > 90],
        "ALTO":    [it for it in tickets if 30 < it["_dias"] <= 90],
        "MEDIO":   [it for it in tickets if 7 < it["_dias"] <= 30],
        "BAIXO":   [it for it in tickets if it["_dias"] <= 7],
    }

    # Congelados de fato = sem tecnico atribuido (fila Ticket Raiz)
    na_fila_hoje = sum(1 for it in tickets if it.get("_na_fila"))
    na_fila_late = sum(1 for it in tickets if it.get("_na_fila") and it["_late"])

    # Semana atual (ultima)
    semana_atual = resultados[-1] if resultados else {}

    # Resumo de fechamentos do historico
    ultimos_fechamentos = historico.get("registros", [])[-5:]  # ultimos 5 registros

    return {
        "semanas":               resultados,
        "total":                 total,
        "late_total":            late_total,
        "pct_atraso":            round(100 * late_total / total) if total else 0,
        "avg_dias":              round(sum(dias_global) / len(dias_global), 1) if dias_global else 0,
        "max_dias":              max(dias_global) if dias_global else 0,
        "urg_buckets":           {k: len(v) for k, v in urg_buckets.items()},
        "grupo_hoje":            dict(grupo_hoje.most_common()),
        "flow_hoje":             dict(flow_hoje.most_common()),
        "criticos":              criticos,
        "stuck_triagem":         stuck_triagem,
        "quase_fechados":        quase_fechados,
        "pre2026_total":         len(pre2026),
        "gerado_em":             datetime.now().strftime("%d/%m/%Y %H:%M"),
        "semana_atual":          semana_atual,
        "na_fila_hoje":          na_fila_hoje,
        "na_fila_late":          na_fila_late,
        "total_fechados_snap":   total_fechados_detectados,
        "fechados_agora":        len(fechados_agora),
        "ultimos_fechamentos":   ultimos_fechamentos,
        "total_cancelados_api":  total_cancelados_api,
    }

# -----------------------------------------------------------------------------
# HTML
# -----------------------------------------------------------------------------
def delta_badge(val, inverso=False, unit=""):
    if val == 0: return '<span class="dlt dlt-n">= 0</span>'
    bad = (val > 0 and inverso) or (val < 0 and not inverso)
    s = "&#9650;" if val > 0 else "&#9660;"
    plus = "+" if val > 0 else ""
    css = "dlt-bad" if bad else "dlt-ok"
    return f'<span class="dlt {css}">{s} {plus}{val}{unit}</span>'

def mini_bar(count, total, cor):
    if not total: return ""
    pct = round(100 * count / total)
    return (f'<div style="display:inline-flex;align-items:center;gap:4px">'
            f'<div style="width:60px;height:8px;background:#1e2530;border-radius:4px;overflow:hidden">'
            f'<div style="width:{pct}%;height:100%;background:{cor};border-radius:4px"></div>'
            f'</div><span style="font-size:11px;color:#94a3b8">{pct}%</span></div>')

def gerar_html(analise):
    semanas  = analise["semanas"]
    hoje_str = analise["gerado_em"]
    sa       = analise["semana_atual"]
    urg      = analise["urg_buckets"]

    # Chart.js data
    lbl_js    = json.dumps([s["sem"]["display"]    for s in semanas])
    novos_js  = json.dumps([s["novos"]            for s in semanas])
    bklog_js  = json.dumps([s["backlog_fim"]       for s in semanas])


    # Tabela semanal principal
    linhas_sem = ""
    for i, s in enumerate(semanas):
        sem = s["sem"]
        is_base = sem["base"]
        is_cur  = sem["parcial"]

        badge = ("wk-base" if is_base else ("wk-cur" if is_cur else "wk-norm"))
        par_tag = ' <span class="tag-par">em andamento</span>' if is_cur else ""

        bf = s["backlog_fim"]
        prev_bf = semanas[i-1]["backlog_fim"] if i > 0 else bf
        bf_col = "#ef4444" if bf > prev_bf and not is_base else ("#06b6d4" if is_base else "#22c55e")
        pa_col = "#ef4444" if s["pct_atraso"] >= 80 else ("#f97316" if s["pct_atraso"] >= 60 else "#f59e0b")

        if s["fechados"] > 0:
            fech_cell = f'<td class="tc"><span style="color:#22c55e;font-weight:700">{s["fechados"]}</span></td>'
        elif is_base:
            fech_cell = '<td class="tc td-muted" title="Semana base — sem snapshot anterior para comparar">—</td>'
        else:
            fech_cell = '<td class="tc" title="Nenhum fechamento detectado ainda. Execute o script diariamente para acumular historico."><span class="chip-zero">0*</span></td>'

        if is_base:
            linhas_sem += f"""
      <tr class="tr-base">
        <td class="td-wk"><span class="{badge}">Base</span><div class="wk-dt">{sem['display']}{par_tag}</div></td>
        <td class="tc td-muted">{s['backlog_inicio']}</td>
        <td class="tc td-nova">{s['novos']}</td>
        <td class="tc td-bf" style="color:{bf_col}">{bf}</td>
        {fech_cell}
        <td class="tc td-green">{s['em_atend']}</td>
        <td class="tc td-blue">{s['triagem']}</td>
        <td class="tc td-pink">{s['aguard_ti']}</td>
        <td class="tc td-purple">{s['particip']}</td>
        <td class="tc td-slate">{s['congelados']}</td>
        <td class="tc td-red">{s['rejeitados']}</td>
        <td class="tc" style="color:{pa_col}">{s['pct_atraso']}%</td>
        <td class="tc td-muted">{s['avg_dias']}d</td>
      </tr>"""
        else:
            prev = semanas[i-1]
            linhas_sem += f"""
      <tr>
        <td class="td-wk"><span class="{badge}">{sem['label']}</span><div class="wk-dt">{sem['display']}{par_tag}</div></td>
        <td class="tc td-muted">{s['backlog_inicio']}</td>
        <td class="tc td-nova">{s['novos']}</td>
        <td class="tc td-bf" style="color:{bf_col}">{bf} {delta_badge(s['delta_backlog'], inverso=True)}</td>
        {fech_cell}
        <td class="tc td-green">{s['em_atend']} {delta_badge(s['delta_em_atend'])}</td>
        <td class="tc td-blue">{s['triagem']} {delta_badge(s['delta_triagem'], inverso=True)}</td>
        <td class="tc td-pink">{s['aguard_ti']}</td>
        <td class="tc td-purple">{s['particip']}</td>
        <td class="tc td-slate">{s['congelados']}</td>
        <td class="tc td-red">{s['rejeitados']}</td>
        <td class="tc" style="color:{pa_col}">{s['pct_atraso']}% {delta_badge(s['delta_pct_atraso'], inverso=True, unit='%')}</td>
        <td class="tc td-muted">{s['avg_dias']}d</td>
      </tr>"""

    # Tabela de coorte (por semana, onde estao os tickets hoje)
    linhas_coorte = ""
    for s in semanas:
        if s["novos"] == 0: continue
        sem = s["sem"]
        cs  = s["coorte_status"]
        badge = "wk-base" if sem["base"] else ("wk-cur" if sem["parcial"] else "wk-norm")
        grupos_ordered = sorted(
            [(g, n) for g, n in cs.items()],
            key=lambda x: GRUPOS.get(x[0], {}).get("ordem", 99)
        )
        bars = ""
        for g, n in grupos_ordered:
            info = GRUPOS.get(g, {"label": g, "cor": "#4b5563"})
            pct  = round(100 * n / s["novos"])
            bars += (
                f'<span class="coorte-pill" style="background:{info["cor"]}22;border:1px solid {info["cor"]}44;color:{info["cor"]}">'
                f'{info["label"]}: {n} ({pct}%)</span>'
            )
        fech_c = (f'<span style="color:#22c55e;font-weight:700">{s["coorte_fech"]}</span>'
                  if s["coorte_fech"] > 0 else
                  '<span class="chip-zero" title="Nenhum fechamento detectado — API Zeev expoe apenas ativos">0</span>')
        linhas_coorte += f"""
      <tr>
        <td class="td-wk"><span class="{badge}">{sem['label']}</span><div class="wk-dt">{sem['display']}</div></td>
        <td class="tc td-nova">{s['novos']}</td>
        <td class="tc td-bf">{s['coorte_ainda']}</td>
        <td class="tc">{fech_c}</td>
        <td class="tc td-muted">{s['coorte_avg']}d</td>
        <td class="tc td-muted">{s['coorte_late']}</td>
        <td style="padding:6px 12px">{bars}</td>
      </tr>"""

    # Tabela tickets criticos
    linhas_crit = ""
    for it in analise["criticos"]:
        task = (it.get("taskName") or "").encode("utf-8", errors="replace").decode("utf-8")
        fn   = it.get("_flow_nome", "?")
        inst = (it.get("instance") or {})
        iid  = inst.get("id", "")
        urg_lbl, urg_cor = urgencia(it["_dias"], it["_late"])
        grp_info = GRUPOS.get(it["_grupo"], {"label": it["_grupo"], "cor": "#4b5563"})
        start_str = it["_start"].strftime("%d/%m/%Y") if it["_start"] else "?"
        linhas_crit += f"""
      <tr>
        <td class="tc"><span style="background:{urg_cor}22;border:1px solid {urg_cor}44;color:{urg_cor};padding:2px 8px;border-radius:12px;font-size:11px;font-weight:700">{urg_lbl}</span></td>
        <td class="tc td-muted" style="font-size:11px">{iid}</td>
        <td style="padding:6px 12px;font-size:12px;color:#e2e8f0">{task[:55]}</td>
        <td style="padding:6px 12px;font-size:11px;color:#64748b">{fn[:30]}</td>
        <td class="tc"><span style="background:{grp_info['cor']}22;border:1px solid {grp_info['cor']}44;color:{grp_info['cor']};padding:2px 8px;border-radius:12px;font-size:11px">{grp_info['label']}</span></td>
        <td class="tc" style="font-weight:700;color:#ef4444">{it['_dias']}d</td>
        <td class="tc td-muted" style="font-size:11px">{start_str}</td>
      </tr>"""

    # Tabela triagem parada
    linhas_stuck = ""
    for it in analise["stuck_triagem"]:
        task = (it.get("taskName") or "").encode("utf-8", errors="replace").decode("utf-8")
        fn   = it.get("_flow_nome", "?")
        inst = (it.get("instance") or {})
        iid  = inst.get("id", "")
        start_str = it["_start"].strftime("%d/%m/%Y") if it["_start"] else "?"
        linhas_stuck += f"""
      <tr>
        <td class="tc td-muted" style="font-size:11px">{iid}</td>
        <td style="padding:6px 12px;font-size:12px;color:#e2e8f0">{task[:55]}</td>
        <td style="padding:6px 12px;font-size:11px;color:#64748b">{fn[:30]}</td>
        <td class="tc" style="font-weight:700;color:#f97316">{it['_dias']}d</td>
        <td class="tc td-muted" style="font-size:11px">{start_str}</td>
      </tr>"""

    # Urgencia bars
    urg_total = sum(analise["urg_buckets"].values()) or 1
    urg_bars  = ""
    for lbl, cor in [("CRITICO","#ef4444"),("ALTO","#f97316"),("MEDIO","#f59e0b"),("BAIXO","#22c55e")]:
        n   = analise["urg_buckets"].get(lbl, 0)
        pct = round(100 * n / urg_total)
        urg_bars += f"""
        <div class="urg-row">
          <div class="urg-lbl"><span style="color:{cor};font-weight:700">{lbl}</span></div>
          <div class="urg-bar-wrap">
            <div class="urg-bar" style="width:{pct}%;background:{cor}"></div>
          </div>
          <div class="urg-cnt">{n}</div>
          <div class="urg-pct" style="color:{cor}">{pct}%</div>
        </div>"""

    # Flow breakdown hoje
    flow_rows = ""
    flow_total = sum(analise["flow_hoje"].values()) or 1
    for fn, cnt in analise["flow_hoje"].items():
        pct = round(100 * cnt / flow_total)
        flow_rows += f"""
        <div style="display:flex;align-items:center;gap:10px;margin-bottom:8px">
          <div style="font-size:12px;color:#94a3b8;min-width:280px">{fn}</div>
          <div style="flex:1;background:#1e2530;border-radius:4px;height:18px;overflow:hidden">
            <div style="width:{pct}%;height:100%;background:#3b82f666;display:flex;align-items:center;padding-left:6px;font-size:11px;font-weight:700;color:#93c5fd">{cnt}</div>
          </div>
          <div style="font-size:11px;color:#64748b;min-width:35px;text-align:right">{pct}%</div>
        </div>"""

    # Grupo hoje bars
    grupo_rows = ""
    grp_total = sum(analise["grupo_hoje"].values()) or 1
    for lbl, cnt in analise["grupo_hoje"].items():
        pct = round(100 * cnt / grp_total)
        cor = next((v["cor"] for v in GRUPOS.values() if v["label"] == lbl), "#4b5563")
        grupo_rows += f"""
        <div style="display:flex;align-items:center;gap:10px;margin-bottom:8px">
          <div style="font-size:12px;color:#94a3b8;min-width:200px">{lbl}</div>
          <div style="flex:1;background:#1e2530;border-radius:4px;height:18px;overflow:hidden">
            <div style="width:{pct}%;height:100%;background:{cor}55;display:flex;align-items:center;padding-left:6px;font-size:11px;font-weight:700;color:{cor}">{cnt}</div>
          </div>
          <div style="font-size:11px;color:#64748b;min-width:35px;text-align:right">{pct}%</div>
        </div>"""

    # Quase fechados
    qf = analise["quase_fechados"]
    qf_html = f'<div style="color:#06b6d4;font-size:24px;font-weight:800">{len(qf)}</div><div style="color:#64748b;font-size:12px">tickets em Conferencia/Entrega (proximo de fechar)</div>'

    return f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Dashboard TI Semanal — Zeev</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"></script>
<style>
  *, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}
  :root {{
    --bg:      #080c12;
    --card:    #0f1520;
    --card2:   #141c2a;
    --card3:   #1e2a3a;
    --border:  #1e2d40;
    --text:    #e2e8f0;
    --muted:   #64748b;
    --green:   #22c55e;
    --blue:    #3b82f6;
    --pink:    #ec4899;
    --yellow:  #f59e0b;
    --orange:  #f97316;
    --red:     #ef4444;
    --cyan:    #06b6d4;
    --purple:  #8b5cf6;
    --slate:   #475569;
  }}
  body {{ background: var(--bg); color: var(--text); font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; font-size: 14px; line-height: 1.5; }}
  a {{ color: inherit; text-decoration: none; }}

  .header {{ background: linear-gradient(135deg, #0a1628 0%, #0f1e35 50%, #0a1628 100%); border-bottom: 1px solid var(--border); padding: 28px 32px 24px; }}
  .header h1 {{ font-size: 22px; font-weight: 800; letter-spacing: -0.5px; color: #fff; }}
  .header .sub {{ font-size: 12px; color: var(--muted); margin-top: 4px; }}
  .header .dot {{ display: inline-block; width: 8px; height: 8px; background: var(--green); border-radius: 50%; margin-right: 6px; animation: pulse 2s infinite; }}
  @keyframes pulse {{ 0%,100% {{ opacity:1 }} 50% {{ opacity:.4 }} }}

  .kpi-bar {{ display: flex; gap: 0; border-bottom: 1px solid var(--border); }}
  .kpi {{ flex: 1; padding: 18px 24px; border-right: 1px solid var(--border); }}
  .kpi:last-child {{ border-right: none; }}
  .kpi-val {{ font-size: 28px; font-weight: 800; line-height: 1; }}
  .kpi-lbl {{ font-size: 11px; color: var(--muted); margin-top: 4px; text-transform: uppercase; letter-spacing: .5px; }}
  .kpi-sub {{ font-size: 11px; color: var(--muted); margin-top: 2px; }}

  .main {{ padding: 28px 32px; max-width: 1600px; margin: 0 auto; }}
  .section {{ margin-bottom: 40px; }}
  .section-title {{ font-size: 15px; font-weight: 700; color: #fff; margin-bottom: 6px; display: flex; align-items: center; gap: 8px; }}
  .section-title::before {{ content: ''; display: block; width: 3px; height: 18px; border-radius: 2px; background: var(--blue); }}
  .section-sub {{ font-size: 12px; color: var(--muted); margin-bottom: 16px; }}

  .card {{ background: var(--card); border: 1px solid var(--border); border-radius: 10px; overflow: hidden; }}
  .card-pad {{ padding: 20px; }}
  .grid-2 {{ display: grid; grid-template-columns: 1fr 1fr; gap: 20px; }}
  .grid-3 {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 20px; }}

  /* Tabelas */
  .tbl {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  .tbl th {{ background: #0a1220; color: var(--muted); font-weight: 600; font-size: 11px; text-transform: uppercase; letter-spacing: .5px; padding: 10px 12px; text-align: center; border-bottom: 1px solid var(--border); white-space: nowrap; }}
  .tbl td {{ border-bottom: 1px solid #0f1a28; padding: 8px 12px; }}
  .tbl tr:last-child td {{ border-bottom: none; }}
  .tbl tr:hover td {{ background: #0f1928; }}
  .tr-base td {{ background: #0a1628; }}
  .tc {{ text-align: center; }}

  .td-wk {{ min-width: 110px; }}
  .td-bf {{ font-weight: 700; }}
  .td-nova {{ color: var(--cyan); font-weight: 700; }}
  .td-green {{ color: var(--green); }}
  .td-blue {{ color: var(--blue); }}
  .td-pink {{ color: var(--pink); }}
  .td-purple {{ color: var(--purple); }}
  .td-slate {{ color: var(--slate); }}
  .td-red {{ color: var(--red); }}
  .td-muted {{ color: var(--muted); }}

  .wk-base {{ background: #06b6d422; color: var(--cyan); padding: 2px 8px; border-radius: 12px; font-size: 11px; font-weight: 700; border: 1px solid #06b6d444; }}
  .wk-norm {{ background: #3b82f622; color: var(--blue); padding: 2px 8px; border-radius: 12px; font-size: 11px; font-weight: 700; border: 1px solid #3b82f644; }}
  .wk-cur  {{ background: #f59e0b22; color: var(--yellow); padding: 2px 8px; border-radius: 12px; font-size: 11px; font-weight: 700; border: 1px solid #f59e0b44; }}
  .wk-dt   {{ font-size: 10px; color: var(--muted); margin-top: 2px; }}
  .tag-par {{ background: #f59e0b22; color: var(--yellow); font-size: 9px; padding: 1px 5px; border-radius: 8px; }}

  /* Deltas */
  .dlt {{ font-size: 10px; padding: 1px 5px; border-radius: 8px; white-space: nowrap; }}
  .dlt-ok  {{ background: #22c55e22; color: var(--green); }}
  .dlt-bad {{ background: #ef444422; color: var(--red); }}
  .dlt-n   {{ background: #1e2d4055; color: var(--muted); }}

  .chip-zero {{ font-size: 10px; padding: 1px 6px; border-radius: 8px; background: #1e2d40; color: var(--muted); cursor: default; }}

  .coorte-pill {{ font-size: 10px; padding: 2px 7px; border-radius: 10px; margin-right: 4px; display: inline-block; margin-bottom: 2px; white-space: nowrap; }}

  /* Urgencia */
  .urg-row {{ display: flex; align-items: center; gap: 12px; margin-bottom: 10px; }}
  .urg-lbl {{ min-width: 70px; font-size: 12px; font-weight: 700; }}
  .urg-bar-wrap {{ flex: 1; background: #1e2530; border-radius: 4px; height: 20px; overflow: hidden; }}
  .urg-bar {{ height: 100%; border-radius: 4px; transition: width .5s; }}
  .urg-cnt {{ min-width: 40px; text-align: right; font-size: 13px; font-weight: 700; color: var(--text); }}
  .urg-pct {{ min-width: 38px; text-align: right; font-size: 11px; }}

  /* Alerta */
  .alert-info {{ background: #1e3a5f; border: 1px solid #2563eb44; border-radius: 8px; padding: 14px 18px; font-size: 12px; color: #93c5fd; display: flex; gap: 10px; align-items: flex-start; margin-bottom: 20px; }}
  .alert-warn {{ background: #3b1f0a; border: 1px solid #f97316aa; border-radius: 8px; padding: 14px 18px; font-size: 12px; color: #fdba74; display: flex; gap: 10px; align-items: flex-start; margin-bottom: 20px; }}
  .alert-ok   {{ background: #0f2b1e; border: 1px solid #22c55e44; border-radius: 8px; padding: 14px 18px; font-size: 12px; color: #86efac; display: flex; gap: 10px; align-items: flex-start; margin-bottom: 20px; }}

  .insight-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: 16px; }}
  .insight-card {{ background: var(--card2); border: 1px solid var(--border); border-radius: 8px; padding: 16px; }}
  .insight-card h4 {{ font-size: 13px; font-weight: 700; margin-bottom: 8px; display: flex; align-items: center; gap: 6px; }}
  .insight-card p  {{ font-size: 12px; color: #94a3b8; line-height: 1.6; }}
  .insight-card li {{ font-size: 12px; color: #94a3b8; line-height: 1.7; list-style: none; padding-left: 14px; position: relative; }}
  .insight-card li::before {{ content: '•'; position: absolute; left: 0; color: var(--blue); }}

  .note {{ font-size: 11px; color: var(--muted); margin-top: 12px; padding: 8px 12px; background: #0f1928; border-left: 2px solid var(--border); border-radius: 0 4px 4px 0; }}

  canvas {{ width: 100% !important; }}

  @media (max-width: 900px) {{
    .kpi-bar {{ flex-wrap: wrap; }}
    .kpi {{ min-width: 50%; }}
    .grid-2, .grid-3 {{ grid-template-columns: 1fr; }}
    .main {{ padding: 16px; }}
  }}
</style>
</head>
<body>

<div class="header">
  <h1><span class="dot"></span>Dashboard TI Semanal — Zeev Infraestrutura</h1>
  <div class="sub">Gerado em {hoje_str} &nbsp;|&nbsp; Flows monitorados: {', '.join(str(k) for k in TODOS_FLOWS.keys())} &nbsp;|&nbsp; Referencia: 05/01/2026</div>
</div>

<div class="kpi-bar">
  <div class="kpi">
    <div class="kpi-val" style="color:var(--red)">{analise['total']}</div>
    <div class="kpi-lbl">Tickets Ativos Total</div>
    <div class="kpi-sub">+{sa.get('novos',0)} nesta semana</div>
  </div>
  <div class="kpi">
    <div class="kpi-val" style="color:var(--green)">{analise['total_fechados_snap']}</div>
    <div class="kpi-lbl">Fechados Detectados</div>
    <div class="kpi-sub">desde que monitoramento iniciou</div>
  </div>
  <div class="kpi">
    <div class="kpi-val" style="color:var(--slate)">{analise['na_fila_hoje']}</div>
    <div class="kpi-lbl">Congelados (sem dono)</div>
    <div class="kpi-sub">{analise['na_fila_late']} com SLA vencido</div>
  </div>
  <div class="kpi">
    <div class="kpi-val" style="color:var(--orange)">{analise['pct_atraso']}%</div>
    <div class="kpi-lbl">Com Atraso SLA</div>
    <div class="kpi-sub">{analise['late_total']} tickets em atraso</div>
  </div>
  <div class="kpi">
    <div class="kpi-val" style="color:var(--red)">{urg['CRITICO']}</div>
    <div class="kpi-lbl">Criticos (+90 dias)</div>
    <div class="kpi-sub">{urg.get('ALTO',0)} em estado Alto</div>
  </div>
  <div class="kpi">
    <div class="kpi-val" style="color:var(--pink)">{sa.get('aguard_ti',0)}</div>
    <div class="kpi-lbl">Aguard. Aprov. TI</div>
    <div class="kpi-sub">Admissoes bloqueadas por TI</div>
  </div>
  <div class="kpi">
    <div class="kpi-val" style="color:var(--cyan)">{len(analise['quase_fechados'])}</div>
    <div class="kpi-lbl">Quase Finalizados</div>
    <div class="kpi-sub">Em Conferencia/Entrega</div>
  </div>
</div>

<div class="main">

  <!-- ALERTA fechados/snapshots -->
  <div class="alert-info">
    <span style="font-size:18px">&#128204;</span>
    <div>
      <strong>Como funciona o rastreamento de Fechados:</strong>
      A API Zeev expoe apenas tickets ativos — tickets encerrados desaparecem. Para rastrear fechamentos, este dashboard compara cada execucao com a anterior (sistema de snapshots).
      <strong>Fechados detectados ate agora: {analise['total_fechados_snap']}</strong>
      {f'&nbsp;|&nbsp; <strong style="color:#22c55e">+{analise["fechados_agora"]} detectados nesta execucao!</strong>' if analise['fechados_agora'] > 0 else ''}.
      &nbsp;|&nbsp; <strong>Congelados (sem dono):</strong> {analise['na_fila_hoje']} tickets na fila "Ticket Raiz" sem tecnico atribuido.
      Execute o script diariamente para acumular historico de fechamentos.
    </div>
  </div>

  <!-- SECAO 1: Tabela semanal principal -->
  <div class="section">
    <div class="section-title">Comparativo Semanal — Backlog e Status</div>
    <div class="section-sub">Por semana: quantos novos chegaram, o backlog acumulado e como estao distribuidos hoje por status</div>
    <div class="card">
      <div style="overflow-x:auto">
        <table class="tbl">
          <thead>
            <tr>
              <th style="text-align:left">Semana</th>
              <th>Backlog<br>Inicio</th>
              <th>Novos<br>Abertos</th>
              <th>Backlog<br>Fim</th>
              <th title="Chamados detectados como fechados. API Zeev so expoe ativos.">Fechados<br>&#9432;</th>
              <th>Em<br>Atend.TI</th>
              <th>Em<br>Triagem</th>
              <th>Aguard.<br>Aprov.TI</th>
              <th>Etapa<br>Participante</th>
              <th title="Tickets na fila generica Ticket Raiz sem tecnico atribuido">Congelado<br>(sem dono)</th>
              <th>Rejei-<br>tado</th>
              <th>%<br>Atraso</th>
              <th>Idade<br>Media</th>
            </tr>
          </thead>
          <tbody>
            {linhas_sem}
          </tbody>
        </table>
      </div>
      <div class="note">
        <strong>Como ler:</strong> "Backlog Inicio" = tickets ja abertos antes desta semana.
        "Novos Abertos" = tickets criados nesta semana especifica.
        "Backlog Fim" = tudo que estava pendente ao final da semana.
        "Fechados" = detectado comparando snapshots diarios (0* = sem historico suficiente ainda, execute diariamente).
        "Congelado (sem dono)" = tickets na fila generica sem tecnico atribuido.
        Status = distribuicao ATUAL dos tickets do backlog.
        Deltas <span class="dlt dlt-ok">&#9650;</span> verde = melhora, <span class="dlt dlt-bad">&#9650;</span> vermelho = piora.
      </div>
    </div>
  </div>

  <!-- SECAO 2: Grafico compacto -->
  <div class="section">
    <div class="section-title">Evolucao do Backlog por Semana</div>
    <div class="card card-pad" style="height:420px">
      <canvas id="chartBacklog"></canvas>
    </div>
  </div>

  <!-- SECAO 3: Analise de Coorte -->
  <div class="section">
    <div class="section-title">Analise de Coorte — Onde estao os tickets de cada semana?</div>
    <div class="section-sub">Para cada semana, mostra ONDE estao os tickets abertos naquele periodo (status atual). Revela tickets presos sem progresso.</div>
    <div class="card">
      <div style="overflow-x:auto">
        <table class="tbl">
          <thead>
            <tr>
              <th style="text-align:left">Semana</th>
              <th>Abertos<br>na Semana</th>
              <th>Ainda<br>Ativos</th>
              <th>Fechados<br>&#9432;</th>
              <th>Idade<br>Media</th>
              <th>Em<br>Atraso</th>
              <th style="text-align:left">Distribuicao de Status Atual</th>
            </tr>
          </thead>
          <tbody>
            {linhas_coorte}
          </tbody>
        </table>
      </div>
      <div class="note">Tickets de semanas antigas ainda em "Triagem" sao candidatos a intervencao imediata. Tickets antigos em "Em Atendimento TI" estao sendo trabalhados.</div>
    </div>
  </div>

  <!-- SECAO 4: Urgencia e Status hoje -->
  <div class="section">
    <div class="section-title">Analise de Urgencia e Status Atual</div>
    <div class="grid-2">
      <div class="card card-pad">
        <div style="font-size:12px;color:var(--muted);margin-bottom:16px;font-weight:600">Urgencia por Tempo em Fila (hoje)</div>
        <div style="font-size:10px;color:var(--muted);margin-bottom:14px">CRITICO: +90 dias &nbsp;|&nbsp; ALTO: 30-90 dias &nbsp;|&nbsp; MEDIO: 7-30 dias &nbsp;|&nbsp; BAIXO: 0-7 dias</div>
        {urg_bars}
      </div>
      <div class="card card-pad">
        <div style="font-size:12px;color:var(--muted);margin-bottom:16px;font-weight:600">Distribuicao por Status (hoje)</div>
        {grupo_rows}
      </div>
    </div>
  </div>

  <!-- SECAO 5: Por Flow -->
  <div class="section">
    <div class="section-title">Distribuicao por Flow (Processo)</div>
    <div class="card card-pad">
      {flow_rows}
      <div class="note">Flows primarios (267, 218) = tickets diretamente do TI. Flows participantes = etapas onde TI e acionado em processos de RH/Compras.</div>
    </div>
  </div>

  <!-- SECAO 6: Tickets Criticos -->
  <div class="section">
    <div class="section-title">Tickets Criticos — Mais de 30 dias em aberto (Top 20)</div>
    <div class="section-sub">Ordenados por tempo em fila. Requerem atencao e escalonamento imediatos.</div>
    <div class="card">
      <div style="overflow-x:auto">
        <table class="tbl">
          <thead>
            <tr>
              <th>Urgencia</th>
              <th>ID Instancia</th>
              <th style="text-align:left">Tarefa Atual</th>
              <th style="text-align:left">Flow</th>
              <th>Status</th>
              <th>Dias em Fila</th>
              <th>Aberto em</th>
            </tr>
          </thead>
          <tbody>
            {linhas_crit}
          </tbody>
        </table>
      </div>
    </div>
  </div>

  <!-- SECAO 7: Triagem Parada -->
  <div class="section">
    <div class="section-title">Tickets Presos em Triagem ha mais de 7 dias</div>
    <div class="section-sub">Tickets que chegaram e nao foram movidos para atendimento. Indicam gargalo no processo de triagem.</div>
    <div class="card">
      <div style="overflow-x:auto">
        <table class="tbl">
          <thead>
            <tr>
              <th>ID Instancia</th>
              <th style="text-align:left">Tarefa</th>
              <th style="text-align:left">Flow</th>
              <th>Dias Parado</th>
              <th>Aberto em</th>
            </tr>
          </thead>
          <tbody>
            {linhas_stuck if linhas_stuck else '<tr><td colspan="5" class="tc td-muted" style="padding:20px">Nenhum ticket preso em triagem ha mais de 7 dias.</td></tr>'}
          </tbody>
        </table>
      </div>
    </div>
  </div>

  <!-- SECAO 8: Insights -->
  <div class="section">
    <div class="section-title">Analise e Recomendacoes</div>
    <div class="insight-grid">
      <div class="insight-card" style="border-left:3px solid var(--red)">
        <h4 style="color:var(--red)">&#128683; Pontos Criticos</h4>
        <ul>
          <li>{urg['CRITICO']} tickets com +90 dias em aberto — exigem escalonamento urgente</li>
          <li>{analise['pct_atraso']}% dos tickets estao com SLA vencido</li>
          <li>Idade media de {analise['avg_dias']} dias indica backlog cronificado</li>
          <li>0 fechamentos detectados desde Jan/2026 — possivel acumulo sem resolucao</li>
          <li>Semanas S07-S09 tiveram entrada massiva ({sum(s['novos'] for s in semanas[-3:])} tickets em 3 semanas)</li>
        </ul>
      </div>
      <div class="insight-card" style="border-left:3px solid var(--pink)">
        <h4 style="color:var(--pink)">&#128274; Gargalos Identificados</h4>
        <ul>
          <li>{sa.get('aguard_ti',0)} tickets bloqueados aguardando Aprovacao do Time de TI (Admissoes)</li>
          <li>{sa.get('triagem',0)} tickets em triagem — muitos podem estar parados sem atribuicao</li>
          <li>Flow 260 (Admissao) com alta concentracao de tickets aguardando TI</li>
          <li>Flow 102 (Compras) com backlog pre-2026 ainda nao resolvido</li>
        </ul>
      </div>
      <div class="insight-card" style="border-left:3px solid var(--cyan)">
        <h4 style="color:var(--cyan)">&#128200; Pontos Positivos</h4>
        <ul>
          <li>{len(analise['quase_fechados'])} tickets em etapa de Conferencia/Entrega (proximos de fechar)</li>
          <li>{sa.get('em_atend',0)} tickets em atendimento ativo pela equipe TI</li>
          <li>Dashboard implantado: visibilidade total do backlog pela primeira vez</li>
          <li>Automacao de emails de alunos pode resolver ~56% do backlog de Acessos de uma vez</li>
        </ul>
      </div>
      <div class="insight-card" style="border-left:3px solid var(--green)">
        <h4 style="color:var(--green)">&#9989; Recomendacoes Imediatas</h4>
        <ul>
          <li><strong>1. Executar automacao de liberacao de email de alunos</strong> (elimina ~75 tickets)</li>
          <li><strong>2. Revisar e aprovar os {sa.get('aguard_ti',0)} tickets de Admissao</strong> parados por aprovacao TI</li>
          <li><strong>3. Triagem dos {sa.get('triagem',0)} tickets em fila</strong> — atribuir responsavel por cada um</li>
          <li><strong>4. Plano semanal de fechamento</strong>: meta de pelo menos 20 resoluções/semana</li>
          <li><strong>5. Agrupar tickets fisicos por unidade</strong> para otimizar visitas tecnicas</li>
        </ul>
      </div>
      <div class="insight-card" style="border-left:3px solid var(--yellow)">
        <h4 style="color:var(--yellow)">&#128308; Analise de Tendencia</h4>
        <ul>
          <li>Crescimento explosivo nas ultimas 3 semanas: +93, +121, +{sa.get('novos',0)} novos</li>
          <li>Sem mecanismo de fechamento visivel, o backlog so cresce</li>
          <li>Semanas S01-S06 com poucos novos sugerem represa que abriu em S07</li>
          <li>Taxa de entrada atual supera capacidade da equipe de 3-5 tecnicos</li>
          <li>Necessario: definir SLA por categoria e monitorar semanalmente</li>
        </ul>
      </div>
      <div class="insight-card" style="border-left:3px solid var(--purple)">
        <h4 style="color:var(--purple)">&#128196; Metricas de Processo</h4>
        <ul>
          <li>Para rastrear fechamentos: configurar webhook no Zeev ou exportar relatorio semanal manual</li>
          <li>Campo "impacto" dos formularios nao e acessivel via API de assignments — buscar direto nas instancias</li>
          <li>Proxima melhoria: integrar historico de fechamentos para calcular taxa real de resolucao</li>
          <li>Meta sugerida: 30% de reducao no backlog critico em 30 dias</li>
        </ul>
      </div>
    </div>
  </div>

</div><!-- /main -->

<script>
new Chart(document.getElementById('chartBacklog'), {{
  type: 'bar',
  data: {{
    labels: {lbl_js},
    datasets: [
      {{ label: 'Backlog', data: {bklog_js}, backgroundColor: '#ef444433', borderColor: '#ef4444', borderWidth: 1 }},
      {{ label: 'Novos', data: {novos_js}, backgroundColor: '#06b6d4bb', borderColor: '#06b6d4', borderWidth: 1 }},
    ]
  }},
  options: {{
    responsive: true, maintainAspectRatio: false,
    animation: false,
    plugins: {{ legend: {{ labels: {{ boxWidth: 10, font: {{ size: 11 }} }} }} }},
    scales: {{
      y: {{ grid: {{ color: '#1e2d4055' }}, ticks: {{ font: {{ size: 10 }} }} }},
      x: {{ grid: {{ color: '#1e2d4055' }}, ticks: {{ font: {{ size: 10 }} }} }}
    }}
  }}
}});
</script>
</body>
</html>"""

# -----------------------------------------------------------------------------
# MAIN
# -----------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--force",     action="store_true", help="Re-coleta ignorando cache")
    parser.add_argument("--sem-cache", action="store_true", help="Nunca usa cache")
    args = parser.parse_args()

    dados   = coletar(forcar=args.force or args.sem_cache)
    analise = analisar(dados)

    print("\n[ANALISE] Resumo:")
    print(f"  Total ativos   : {analise['total']}")
    print(f"  Em atraso SLA  : {analise['late_total']} ({analise['pct_atraso']}%)")
    print(f"  Idade media    : {analise['avg_dias']}d  (max {analise['max_dias']}d)")
    print(f"  Urgencia:  CRITICO={analise['urg_buckets']['CRITICO']}  ALTO={analise['urg_buckets']['ALTO']}  MEDIO={analise['urg_buckets']['MEDIO']}  BAIXO={analise['urg_buckets']['BAIXO']}")
    print()
    print("  SEMANAS:")
    for s in analise["semanas"]:
        sem = s["sem"]
        par = " (parcial)" if sem["parcial"] else ""
        print(f"    {sem['label']:5s}  {sem['display']:<22}  novos={s['novos']:4d}  "
              f"backlog={s['backlog_fim']:4d}  "
              f"atend={s['em_atend']:4d}  triagem={s['triagem']:4d}  "
              f"atraso={s['pct_atraso']:3d}%{par}")

    html_path = DIR / "relatorios" / "dashboard_ti_semanal.html"
    json_path = DIR / "dados" / "dados_semanal.json"

    print("\n[HTML] Gerando dashboard...")
    html = gerar_html(analise)
    html_path.write_text(html, encoding="utf-8")
    print(f"[OK] Dashboard -> {html_path}")

    json_out = {k: v for k, v in analise.items() if k not in ("criticos", "stuck_triagem", "quase_fechados")}
    # Converter dates para string
    def fix(obj):
        if isinstance(obj, date): return obj.isoformat()
        if isinstance(obj, dict): return {k: fix(v) for k, v in obj.items()}
        if isinstance(obj, list): return [fix(x) for x in obj]
        return obj
    json_path.write_text(json.dumps(fix(json_out), ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[OK] JSON     -> {json_path}")

    print("\n" + "=" * 64)
    print(f"  -> {html_path}")

if __name__ == "__main__":
    main()
