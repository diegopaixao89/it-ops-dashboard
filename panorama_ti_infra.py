#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
PANORAMA COMPLETO — [TI] Solicitacoes Infraestrutura v.1 (Flow 267)
=====================================================================
Dashboard profissional com TODOS os dados possiveis dos chamados ativos:
- KPIs gerais
- Distribuicao por tecnico (assignee)
- Distribuicao por categoria, unidade, impacto, urgencia
- Analise de envelhecimento (aging)
- Tabela completa filtravel e ordenavel
- Dados exportaveis

Uso:
    python panorama_ti_infra.py
    python panorama_ti_infra.py --force   # ignora cache

Saida:
    relatorios/panorama_ti_infra_YYYY-MM-DD.html
    dados/panorama_ti_infra.json
"""

import os, sys, json, time, argparse, requests
from pathlib import Path
from collections import defaultdict, Counter
from datetime import datetime, timedelta, date
from dotenv import load_dotenv
from statistics import median

DIR = Path(__file__).parent
(DIR / "dados").mkdir(exist_ok=True)
(DIR / "relatorios").mkdir(exist_ok=True)

load_dotenv(DIR / ".env")

ZEEV_URL   = os.getenv("ZEEV_URL",   "https://raizeducacao.zeev.it")
ZEEV_TOKEN = os.getenv("ZEEV_TOKEN", "")
HEADERS    = {"Authorization": f"Bearer {ZEEV_TOKEN}", "Content-Type": "application/json"}

FLOW_ID   = 267
FLOW_NOME = "[TI] Solicitacoes Infraestrutura v.1"

CACHE_PATH = DIR / "dados" / "panorama_cache.json"
CACHE_TTL  = 1800  # 30 min

CAMPOS_INSTANCIA = [
    "categoria", "descricao", "impacto", "urgencia", "unidade",
    "nome", "tipoSolicitacao", "equipamento", "patrimonio",
    "sistemaAfetado", "assunto", "titulo", "problemaOcorrido",
    "acessoSolicitado", "prioridade", "localidade", "setor",
    "ramal", "observacao",
]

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

KW_CATEGORIA = {
    "Acessos":          ["acesso", "senha", "login", "permiss", "usuario", "liberac", "conta", "perfil"],
    "E-mail":           ["e-mail", "email", "caixa postal", "gmail", "smtp", "outlook"],
    "Rede/Internet":    ["rede", "internet", "wifi", "cabo", "roteador", "sem conexao", "vpn"],
    "Impressora":       ["impressora", "toner", "papel", "imprimir", "kyocera", "hp laserjet"],
    "Equipamentos":     ["computador", "notebook", "monitor", "teclado", "mouse", "headset", "webcam"],
    "Software/Sistema": ["sistema", "totvs", "rm", "windows", "office", "teams", "instalar"],
    "Cameras/Seg.":     ["camera", "cftv", "dvr", "nvr", "seguranca"],
    "Telefonia":        ["telefone", "ramal", "voip", "pabx"],
}


def mapear_status(task_name):
    t = (task_name or "").lower()
    for frag, status, grupo in STATUS_RULES:
        if frag in t:
            return status, grupo
    if task_name:
        return task_name[:40], "em_atendimento"
    return "Desconhecido", "desconhecido"


def inferir_categoria(campos):
    """Tenta inferir categoria a partir dos campos do chamado."""
    cat = campos.get("categoria") or campos.get("tipoSolicitacao") or ""
    if cat and cat.strip() not in ("", "-", "null", "None"):
        return cat.strip()
    texto = " ".join(str(v) for v in campos.values() if v).lower()
    for cat_nome, keywords in KW_CATEGORIA.items():
        if any(kw in texto for kw in keywords):
            return cat_nome
    return "Sem categoria"


def urgencia_label(dias):
    if dias > 90:  return "CRITICO"
    if dias > 30:  return "ALTO"
    if dias > 7:   return "MEDIO"
    return "BAIXO"


# ── COLETA ───────────────────────────────────────────────────────────────────
def coletar_assignments():
    """Coleta todos os assignments ativos do flow 267."""
    print(f"\n{'='*60}")
    print(f"  COLETANDO CHAMADOS — Flow {FLOW_ID}")
    print(f"  {datetime.now().strftime('%d/%m/%Y %H:%M:%S')}")
    print(f"{'='*60}")

    todos = []
    for page in range(1, 50):
        try:
            r = requests.get(
                f"{ZEEV_URL}/api/2/assignments",
                headers=HEADERS,
                params={"flowId": FLOW_ID, "recordsPerPage": 100, "pageNumber": page},
                timeout=30,
            )
            r.raise_for_status()
            d = r.json()
            items = d if isinstance(d, list) else d.get("data", d.get("items", []))
            if not items:
                break
            todos.extend(items)
            print(f"  Pagina {page}: {len(items)} assignments (total: {len(todos)})")
            if len(items) < 100:
                break
        except Exception as e:
            print(f"  [ERRO] Pagina {page}: {e}")
            break
        time.sleep(0.12)

    print(f"\n  Total assignments coletados: {len(todos)}")
    return todos


def coletar_detalhes_instancia(instance_id):
    """Busca campos do formulario de uma instancia."""
    try:
        params = [("formFieldNames", c) for c in CAMPOS_INSTANCIA]
        r = requests.get(
            f"{ZEEV_URL}/api/2/instances/{instance_id}",
            headers=HEADERS,
            params=params,
            timeout=20,
        )
        r.raise_for_status()
        data = r.json()
        campos = {}
        for ff in data.get("formFields", []):
            nome = ff.get("name", "")
            valor = ff.get("value")
            if nome and valor and str(valor).strip() not in ("", "null", "None"):
                campos[nome] = str(valor).strip()
        requester = data.get("requester", {})
        team = requester.get("team", {})
        position = requester.get("position", {})
        return {
            "campos": campos,
            "requester_name": requester.get("name", ""),
            "requester_email": requester.get("email", ""),
            "requester_team": team.get("name", ""),
            "requester_position": position.get("name", ""),
        }
    except Exception:
        return {"campos": {}, "requester_name": "", "requester_email": "",
                "requester_team": "", "requester_position": ""}


def processar_chamados(assignments):
    """Monta lista enriquecida de chamados."""
    hoje = date.today()
    chamados = []
    total = len(assignments)

    print(f"\n  Buscando detalhes de {total} chamados...")

    for idx, asgn in enumerate(assignments, 1):
        inst_id = (asgn.get("instance") or {}).get("id", "")
        asgn_id = asgn.get("id", "")
        task    = asgn.get("taskName", "") or ""
        late    = asgn.get("late", False)
        start   = (asgn.get("startDateTime") or "")[:10]
        expire  = (asgn.get("expirationDateTime") or "")[:10]
        assignee_name = (asgn.get("assignee") or {}).get("name", "Nao atribuido")
        assignee_id   = (asgn.get("assignee") or {}).get("id", 0)

        try:
            dias = (hoje - date.fromisoformat(start)).days if start else 0
        except Exception:
            dias = 0

        status, grupo = mapear_status(task)

        # Buscar detalhes da instancia
        if inst_id:
            det = coletar_detalhes_instancia(inst_id)
            if idx % 10 == 0:
                print(f"    [{idx}/{total}] coletados...")
        else:
            det = {"campos": {}, "requester_name": "", "requester_email": "",
                   "requester_team": "", "requester_position": ""}

        campos = det["campos"]
        categoria = inferir_categoria(campos)
        # Unidade: prefere campo do form, fallback para team do requester
        unidade = campos.get("unidade", "") or det.get("requester_team", "")

        chamados.append({
            "assignment_id": asgn_id,
            "instance_id":   inst_id,
            "task":          task,
            "status":        status,
            "grupo":         grupo,
            "late":          late,
            "start":         start,
            "expire":        expire,
            "dias":          dias,
            "urgencia_calc": urgencia_label(dias),
            "assignee_name": assignee_name,
            "assignee_id":   assignee_id,
            "categoria":     categoria,
            "impacto":       campos.get("impacto", ""),
            "urgencia":      campos.get("urgencia", ""),
            "unidade":       unidade,
            "descricao":     campos.get("descricao", campos.get("problemaOcorrido", campos.get("assunto", "")))[:200],
            "titulo":        campos.get("titulo", campos.get("assunto", "")),
            "requester":     det["requester_name"],
            "requester_email": det["requester_email"],
            "requester_cargo": det.get("requester_position", ""),
            "equipamento":   campos.get("equipamento", ""),
            "patrimonio":    campos.get("patrimonio", ""),
            "setor":         campos.get("setor", ""),
            "ramal":         campos.get("ramal", ""),
        })
        time.sleep(0.08)

    print(f"  Todos os {total} chamados processados.\n")
    return chamados


def usar_cache():
    """Retorna dados do cache se valido."""
    if CACHE_PATH.exists():
        try:
            data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
            ts = datetime.fromisoformat(data["timestamp"])
            if (datetime.now() - ts).total_seconds() < CACHE_TTL:
                print(f"  [CACHE] Usando dados de {ts.strftime('%H:%M:%S')} ({len(data['chamados'])} chamados)")
                return data["chamados"]
        except Exception:
            pass
    return None


def salvar_cache(chamados):
    data = {"timestamp": datetime.now().isoformat(), "chamados": chamados}
    CACHE_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


# ── METRICAS ─────────────────────────────────────────────────────────────────
def calcular_metricas(chamados):
    m = {}
    total = len(chamados)
    m["total"] = total

    if total == 0:
        return m

    dias_list = [c["dias"] for c in chamados]
    m["avg_dias"]    = round(sum(dias_list) / total, 1)
    m["median_dias"] = median(dias_list) if dias_list else 0
    m["max_dias"]    = max(dias_list)
    m["min_dias"]    = min(dias_list)
    m["atrasados"]   = sum(1 for c in chamados if c["late"])
    m["pct_atraso"]  = round(m["atrasados"] / total * 100)

    # Por urgencia calculada
    m["por_urgencia"] = dict(Counter(c["urgencia_calc"] for c in chamados))

    # Por status/grupo
    m["por_status"] = dict(Counter(c["status"] for c in chamados).most_common())
    m["por_grupo"]  = dict(Counter(c["grupo"] for c in chamados).most_common())

    # Por tecnico
    tecnicos = defaultdict(list)
    for c in chamados:
        tecnicos[c["assignee_name"]].append(c)
    m["por_tecnico"] = {}
    for nome, lista in sorted(tecnicos.items(), key=lambda x: -len(x[1])):
        dias_t = [c["dias"] for c in lista]
        m["por_tecnico"][nome] = {
            "total": len(lista),
            "avg_dias": round(sum(dias_t) / len(dias_t), 1),
            "max_dias": max(dias_t),
            "atrasados": sum(1 for c in lista if c["late"]),
            "criticos": sum(1 for c in lista if c["urgencia_calc"] == "CRITICO"),
            "altos": sum(1 for c in lista if c["urgencia_calc"] == "ALTO"),
            "categorias": dict(Counter(c["categoria"] for c in lista).most_common()),
            "status": dict(Counter(c["status"] for c in lista).most_common()),
        }

    # Por categoria
    cats = defaultdict(list)
    for c in chamados:
        cats[c["categoria"]].append(c)
    m["por_categoria"] = {}
    for cat, lista in sorted(cats.items(), key=lambda x: -len(x[1])):
        dias_c = [c["dias"] for c in lista]
        m["por_categoria"][cat] = {
            "total": len(lista),
            "avg_dias": round(sum(dias_c) / len(dias_c), 1),
            "max_dias": max(dias_c),
        }

    # Por unidade
    unidades = defaultdict(int)
    for c in chamados:
        u = c["unidade"] or "Sem unidade"
        unidades[u] += 1
    m["por_unidade"] = dict(sorted(unidades.items(), key=lambda x: -x[1]))

    # Aging buckets
    m["aging"] = {
        "0-1d":   sum(1 for d in dias_list if d <= 1),
        "2-3d":   sum(1 for d in dias_list if 2 <= d <= 3),
        "4-7d":   sum(1 for d in dias_list if 4 <= d <= 7),
        "8-14d":  sum(1 for d in dias_list if 8 <= d <= 14),
        "15-30d": sum(1 for d in dias_list if 15 <= d <= 30),
        "31-60d": sum(1 for d in dias_list if 31 <= d <= 60),
        "61-90d": sum(1 for d in dias_list if 61 <= d <= 90),
        ">90d":   sum(1 for d in dias_list if d > 90),
    }

    # Abertura por semana (ultimas 8 semanas)
    from collections import OrderedDict
    semanas = OrderedDict()
    for c in chamados:
        if c["start"]:
            try:
                dt = date.fromisoformat(c["start"])
                iso = dt.isocalendar()
                key = f"S{iso.week:02d}/{iso.year}"
                semanas[key] = semanas.get(key, 0) + 1
            except Exception:
                pass
    m["por_semana"] = dict(sorted(semanas.items())[-8:])

    return m


# ── HTML ─────────────────────────────────────────────────────────────────────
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

URG_CORES = {
    "CRITICO": "#ef4444",
    "ALTO":    "#f97316",
    "MEDIO":   "#f59e0b",
    "BAIXO":   "#22c55e",
}


def gerar_html(chamados, metricas):
    hoje = date.today().strftime("%d/%m/%Y")
    agora = datetime.now().strftime("%d/%m/%Y %H:%M")
    total = metricas["total"]

    # ── KPI cards ──
    kpis = [
        ("Total Ativos",     total,                         "#3b82f6"),
        ("Media Dias",       f"{metricas.get('avg_dias',0)}d", "#8b5cf6"),
        ("Mediana Dias",     f"{metricas.get('median_dias',0)}d", "#06b6d4"),
        ("Max Dias",         f"{metricas.get('max_dias',0)}d",   "#ef4444"),
        ("Atrasados",        f"{metricas.get('atrasados',0)} ({metricas.get('pct_atraso',0)}%)", "#f97316"),
        ("Criticos (>90d)",  metricas.get("por_urgencia",{}).get("CRITICO", 0), "#ef4444"),
        ("Alto (>30d)",      metricas.get("por_urgencia",{}).get("ALTO", 0),    "#f97316"),
        ("Categorias",       len(metricas.get("por_categoria",{})),              "#8b5cf6"),
        ("Filas Ativas",     len(metricas.get("por_tecnico",{})),               "#22c55e"),
    ]
    kpi_html = ""
    for label, val, cor in kpis:
        kpi_html += f"""
        <div class="kpi-card">
          <div class="kpi-value" style="color:{cor}">{val}</div>
          <div class="kpi-label">{label}</div>
        </div>"""

    # ── Distribuicao por Status ──
    status_bars = ""
    for status, count in sorted(metricas.get("por_status", {}).items(), key=lambda x: -x[1]):
        pct = round(count / total * 100) if total else 0
        grupo = "desconhecido"
        for c in chamados:
            if c["status"] == status:
                grupo = c["grupo"]
                break
        cor = GRUPO_CORES.get(grupo, "#374151")
        status_bars += f"""
        <div class="bar-row">
          <span class="bar-label">{status}</span>
          <div class="bar-track"><div class="bar-fill" style="width:{max(pct,2)}%;background:{cor}"></div></div>
          <span class="bar-count">{count} ({pct}%)</span>
        </div>"""

    # ── Por Tecnico ──
    tec_cards = ""
    for nome, info in metricas.get("por_tecnico", {}).items():
        pct_total = round(info["total"] / total * 100) if total else 0
        # status breakdown mini
        status_mini = ""
        for st, cnt in info["status"].items():
            g = "desconhecido"
            for c in chamados:
                if c["status"] == st:
                    g = c["grupo"]
                    break
            cor = GRUPO_CORES.get(g, "#374151")
            status_mini += f'<span class="tag" style="background:{cor}">{st}: {cnt}</span> '

        cat_mini = ""
        for cat, cnt in list(info["categorias"].items())[:5]:
            cat_mini += f'<span class="tag" style="background:#334155">{cat}: {cnt}</span> '

        alert = ""
        if info["criticos"] > 0:
            alert = f'<span class="tag" style="background:#ef4444">!! {info["criticos"]} CRITICOS</span>'
        elif info["altos"] > 0:
            alert = f'<span class="tag" style="background:#f97316">! {info["altos"]} ALTO</span>'

        tec_cards += f"""
        <div class="tech-card">
          <div class="tech-header">
            <div>
              <span class="tech-name">{nome}</span>
              {alert}
            </div>
            <span class="tech-count">{info['total']} chamados ({pct_total}%)</span>
          </div>
          <div class="tech-stats">
            <div class="tech-stat">
              <span class="stat-val">{info['avg_dias']}d</span>
              <span class="stat-lbl">Media</span>
            </div>
            <div class="tech-stat">
              <span class="stat-val">{info['max_dias']}d</span>
              <span class="stat-lbl">Max</span>
            </div>
            <div class="tech-stat">
              <span class="stat-val">{info['atrasados']}</span>
              <span class="stat-lbl">Atrasados</span>
            </div>
            <div class="tech-stat">
              <span class="stat-val">{info['criticos']}</span>
              <span class="stat-lbl">Criticos</span>
            </div>
          </div>
          <div style="margin-top:8px">{status_mini}</div>
          <div style="margin-top:4px">{cat_mini}</div>
        </div>"""

    # ── Por Categoria ──
    cat_bars = ""
    for cat, info in metricas.get("por_categoria", {}).items():
        pct = round(info["total"] / total * 100) if total else 0
        cat_bars += f"""
        <div class="bar-row">
          <span class="bar-label">{cat}</span>
          <div class="bar-track"><div class="bar-fill" style="width:{max(pct,2)}%;background:#8b5cf6"></div></div>
          <span class="bar-count">{info['total']} ({pct}%) — avg {info['avg_dias']}d</span>
        </div>"""

    # ── Por Unidade ──
    unit_bars = ""
    for uni, cnt in list(metricas.get("por_unidade", {}).items())[:15]:
        pct = round(cnt / total * 100) if total else 0
        unit_bars += f"""
        <div class="bar-row">
          <span class="bar-label">{uni[:40]}</span>
          <div class="bar-track"><div class="bar-fill" style="width:{max(pct,2)}%;background:#06b6d4"></div></div>
          <span class="bar-count">{cnt} ({pct}%)</span>
        </div>"""

    # ── Aging ──
    aging = metricas.get("aging", {})
    aging_colors = ["#22c55e", "#22c55e", "#3b82f6", "#f59e0b", "#f59e0b", "#f97316", "#ef4444", "#dc2626"]
    aging_bars = ""
    for (bucket, cnt), cor in zip(aging.items(), aging_colors):
        pct = round(cnt / total * 100) if total else 0
        aging_bars += f"""
        <div class="bar-row">
          <span class="bar-label">{bucket}</span>
          <div class="bar-track"><div class="bar-fill" style="width:{max(pct,2)}%;background:{cor}"></div></div>
          <span class="bar-count">{cnt} ({pct}%)</span>
        </div>"""

    # ── Semanas ──
    semana_bars = ""
    por_semana = metricas.get("por_semana", {})
    max_sem = max(por_semana.values()) if por_semana else 1
    for sem, cnt in por_semana.items():
        pct = round(cnt / max_sem * 100)
        semana_bars += f"""
        <div class="bar-row">
          <span class="bar-label">{sem}</span>
          <div class="bar-track"><div class="bar-fill" style="width:{max(pct,3)}%;background:#3b82f6"></div></div>
          <span class="bar-count">{cnt}</span>
        </div>"""

    # ── Tabela completa ──
    rows_html = ""
    chamados_sorted = sorted(chamados, key=lambda x: -x["dias"])
    for c in chamados_sorted:
        urg_cor = URG_CORES.get(c["urgencia_calc"], "#64748b")
        grupo_cor = GRUPO_CORES.get(c["grupo"], "#374151")
        url = f"https://raizeducacao.zeev.it/instance/{c['instance_id']}" if c['instance_id'] else "#"
        desc_short = (c["descricao"] or c["titulo"] or "-")[:80]
        rows_html += f"""
        <tr data-tecnico="{c['assignee_name']}" data-categoria="{c['categoria']}"
            data-status="{c['status']}" data-urgencia="{c['urgencia_calc']}">
          <td><a href="{url}" target="_blank" class="link-id">#{c['assignment_id']}</a></td>
          <td><span class="tag" style="background:{grupo_cor}">{c['status']}</span></td>
          <td>{c['assignee_name']}</td>
          <td>{c['categoria']}</td>
          <td title="{c.get('descricao','')[:200]}">{desc_short}</td>
          <td>{c['unidade'] or '-'}</td>
          <td>{c['requester'] or '-'}</td>
          <td style="text-align:center"><span class="urg-badge" style="background:{urg_cor}">{c['dias']}d</span></td>
          <td style="text-align:center">{c['start']}</td>
          <td style="text-align:center">{'Sim' if c['late'] else '-'}</td>
        </tr>"""

    # ── Filtros JS ──
    tecnicos_opts = "".join(f'<option value="{n}">{n} ({i["total"]})</option>'
                           for n, i in metricas.get("por_tecnico", {}).items())
    categorias_opts = "".join(f'<option value="{c}">{c} ({i["total"]})</option>'
                             for c, i in metricas.get("por_categoria", {}).items())

    html = f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Panorama TI Infra — {hoje}</title>
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ background: #0a0f1a; color: #e2e8f0; font-family: 'Segoe UI', system-ui, -apple-system, sans-serif; }}

  .top-bar {{
    background: linear-gradient(135deg, #1e3a5f 0%, #0f172a 100%);
    padding: 24px 32px;
    border-bottom: 2px solid #1e40af;
  }}
  .top-bar h1 {{ font-size: 24px; font-weight: 700; }}
  .top-bar .sub {{ color: #94a3b8; font-size: 13px; margin-top: 4px; }}
  .top-bar .badge {{ background: #1e40af; color: #fff; padding: 4px 12px; border-radius: 4px; font-size: 11px; font-weight: 700; display: inline-block; margin-right: 8px; }}

  .container {{ max-width: 1400px; margin: 0 auto; padding: 24px; }}

  .section {{ margin: 28px 0; }}
  .section-title {{
    font-size: 16px; font-weight: 700; color: #f1f5f9;
    padding-bottom: 10px; border-bottom: 1px solid #1e293b;
    margin-bottom: 16px; display: flex; align-items: center; gap: 10px;
  }}
  .section-title .icon {{ font-size: 18px; }}

  /* KPIs */
  .kpi-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(155px, 1fr)); gap: 14px; }}
  .kpi-card {{
    background: linear-gradient(145deg, #1e293b, #0f172a);
    border: 1px solid #334155; border-radius: 12px;
    padding: 18px 14px; text-align: center;
    transition: transform 0.15s, border-color 0.15s;
  }}
  .kpi-card:hover {{ transform: translateY(-2px); border-color: #3b82f6; }}
  .kpi-value {{ font-size: 28px; font-weight: 800; line-height: 1.1; }}
  .kpi-label {{ font-size: 11px; color: #64748b; margin-top: 6px; text-transform: uppercase; letter-spacing: 0.5px; }}

  /* Bars */
  .bar-row {{ display: flex; align-items: center; gap: 10px; padding: 5px 0; }}
  .bar-label {{ min-width: 160px; font-size: 13px; color: #cbd5e1; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
  .bar-track {{ flex: 1; height: 10px; background: #1e293b; border-radius: 5px; overflow: hidden; }}
  .bar-fill {{ height: 100%; border-radius: 5px; transition: width 0.5s ease; }}
  .bar-count {{ min-width: 110px; text-align: right; font-size: 12px; color: #94a3b8; white-space: nowrap; }}

  /* Tech cards */
  .tech-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(420px, 1fr)); gap: 16px; }}
  .tech-card {{
    background: #111827; border: 1px solid #1f2937; border-radius: 12px;
    padding: 16px; transition: border-color 0.15s;
  }}
  .tech-card:hover {{ border-color: #3b82f6; }}
  .tech-header {{ display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 10px; }}
  .tech-name {{ font-size: 15px; font-weight: 700; color: #f1f5f9; }}
  .tech-count {{ font-size: 13px; color: #94a3b8; font-weight: 600; }}
  .tech-stats {{ display: flex; gap: 16px; }}
  .tech-stat {{ text-align: center; }}
  .stat-val {{ display: block; font-size: 18px; font-weight: 700; color: #e2e8f0; }}
  .stat-lbl {{ font-size: 10px; color: #64748b; text-transform: uppercase; }}

  /* Tags */
  .tag {{
    display: inline-block; padding: 2px 8px; border-radius: 4px;
    font-size: 11px; font-weight: 600; color: #fff; margin: 2px;
  }}

  /* Table */
  .table-wrapper {{ overflow-x: auto; margin-top: 12px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 12px; }}
  thead th {{
    background: #1e293b; color: #94a3b8; padding: 10px 8px;
    text-align: left; font-size: 11px; text-transform: uppercase;
    letter-spacing: 0.3px; position: sticky; top: 0; cursor: pointer;
    border-bottom: 2px solid #334155; white-space: nowrap;
  }}
  thead th:hover {{ color: #e2e8f0; }}
  tbody tr {{ border-bottom: 1px solid #1e293b; transition: background 0.1s; }}
  tbody tr:hover {{ background: #1e293b; }}
  tbody td {{ padding: 8px; color: #cbd5e1; }}
  .link-id {{ color: #60a5fa; text-decoration: none; font-weight: 600; }}
  .link-id:hover {{ text-decoration: underline; }}
  .urg-badge {{ padding: 3px 8px; border-radius: 4px; font-size: 11px; font-weight: 700; color: #fff; }}

  /* Filters */
  .filters {{ display: flex; gap: 12px; flex-wrap: wrap; margin-bottom: 16px; align-items: center; }}
  .filters select, .filters input {{
    background: #1e293b; border: 1px solid #334155; color: #e2e8f0;
    padding: 6px 10px; border-radius: 6px; font-size: 12px;
  }}
  .filters select:focus, .filters input:focus {{ border-color: #3b82f6; outline: none; }}
  .filters label {{ font-size: 11px; color: #64748b; text-transform: uppercase; }}
  .filter-group {{ display: flex; flex-direction: column; gap: 3px; }}

  .dual-col {{ display: grid; grid-template-columns: 1fr 1fr; gap: 20px; }}
  @media (max-width: 768px) {{ .dual-col {{ grid-template-columns: 1fr; }} .tech-grid {{ grid-template-columns: 1fr; }} }}

  .panel {{
    background: #111827; border: 1px solid #1f2937; border-radius: 12px;
    padding: 18px;
  }}

  .footer {{
    margin-top: 40px; padding: 16px; text-align: center;
    font-size: 11px; color: #475569; border-top: 1px solid #1e293b;
  }}

  /* Print */
  @media print {{
    body {{ background: #fff; color: #000; }}
    .top-bar {{ background: #f8f9fa; border-bottom: 2px solid #000; }}
    .kpi-card, .tech-card, .panel {{ background: #f8f9fa; border: 1px solid #ccc; }}
    .filters {{ display: none; }}
  }}
</style>
</head>
<body>

<div class="top-bar">
  <div style="display:flex;align-items:center;gap:16px;flex-wrap:wrap">
    <div>
      <span class="badge">PANORAMA COMPLETO</span>
      <span class="badge" style="background:#059669">AO VIVO</span>
    </div>
    <h1>{FLOW_NOME}</h1>
  </div>
  <div class="sub">
    Flow {FLOW_ID} &nbsp;|&nbsp; Gerado em {agora} &nbsp;|&nbsp;
    {total} chamados ativos &nbsp;|&nbsp;
    {len(metricas.get('por_tecnico',{}))} tecnicos
  </div>
</div>

<div class="container">

  <!-- KPIs -->
  <div class="section">
    <div class="section-title"><span class="icon">&#x1F4CA;</span> Indicadores Gerais</div>
    <div class="kpi-grid">{kpi_html}</div>
  </div>

  <!-- Status + Aging -->
  <div class="section dual-col">
    <div class="panel">
      <div class="section-title"><span class="icon">&#x1F4CB;</span> Distribuicao por Status</div>
      {status_bars}
    </div>
    <div class="panel">
      <div class="section-title"><span class="icon">&#x23F3;</span> Envelhecimento (Aging)</div>
      {aging_bars}
    </div>
  </div>

  <!-- Tecnicos -->
  <div class="section">
    <div class="section-title"><span class="icon">&#x1F468;&#x200D;&#x1F4BB;</span> Performance por Tecnico</div>
    <div class="tech-grid">{tec_cards}</div>
  </div>

  <!-- Categoria + Unidade -->
  <div class="section dual-col">
    <div class="panel">
      <div class="section-title"><span class="icon">&#x1F4C2;</span> Distribuicao por Categoria</div>
      {cat_bars}
    </div>
    <div class="panel">
      <div class="section-title"><span class="icon">&#x1F3EB;</span> Distribuicao por Unidade</div>
      {unit_bars}
    </div>
  </div>

  <!-- Semanas -->
  <div class="section">
    <div class="panel">
      <div class="section-title"><span class="icon">&#x1F4C5;</span> Chamados por Semana de Abertura (ultimas 8)</div>
      {semana_bars}
    </div>
  </div>

  <!-- Tabela -->
  <div class="section">
    <div class="section-title"><span class="icon">&#x1F4DD;</span> Todos os Chamados ({total})</div>

    <div class="filters">
      <div class="filter-group">
        <label>Tecnico</label>
        <select id="fTecnico" onchange="filtrar()">
          <option value="">Todos</option>
          {tecnicos_opts}
        </select>
      </div>
      <div class="filter-group">
        <label>Categoria</label>
        <select id="fCategoria" onchange="filtrar()">
          <option value="">Todas</option>
          {categorias_opts}
        </select>
      </div>
      <div class="filter-group">
        <label>Urgencia</label>
        <select id="fUrgencia" onchange="filtrar()">
          <option value="">Todas</option>
          <option value="CRITICO">CRITICO (&gt;90d)</option>
          <option value="ALTO">ALTO (&gt;30d)</option>
          <option value="MEDIO">MEDIO (&gt;7d)</option>
          <option value="BAIXO">BAIXO (&le;7d)</option>
        </select>
      </div>
      <div class="filter-group">
        <label>Buscar</label>
        <input type="text" id="fBusca" placeholder="ID, descricao, solicitante..." oninput="filtrar()" style="min-width:200px">
      </div>
      <div class="filter-group" style="align-self:flex-end">
        <button onclick="limparFiltros()" style="background:#334155;color:#e2e8f0;border:none;padding:6px 14px;border-radius:6px;cursor:pointer;font-size:12px">Limpar</button>
      </div>
      <div class="filter-group" style="align-self:flex-end">
        <span id="rowCount" style="font-size:12px;color:#64748b">{total} resultados</span>
      </div>
    </div>

    <div class="table-wrapper">
    <table id="tabelaChamados">
      <thead>
        <tr>
          <th onclick="sortTable(0)">ID</th>
          <th onclick="sortTable(1)">Status</th>
          <th onclick="sortTable(2)">Tecnico</th>
          <th onclick="sortTable(3)">Categoria</th>
          <th onclick="sortTable(4)">Descricao</th>
          <th onclick="sortTable(5)">Unidade</th>
          <th onclick="sortTable(6)">Solicitante</th>
          <th onclick="sortTable(7)">Dias</th>
          <th onclick="sortTable(8)">Abertura</th>
          <th onclick="sortTable(9)">Atrasado</th>
        </tr>
      </thead>
      <tbody>
        {rows_html}
      </tbody>
    </table>
    </div>
  </div>

  <div class="footer">
    Raiz Educacao — TI Infraestrutura &nbsp;|&nbsp; Dashboard Panoramico &nbsp;|&nbsp;
    Flow {FLOW_ID} &nbsp;|&nbsp; Gerado {agora}
  </div>

</div>

<script>
function filtrar() {{
  const tec = document.getElementById('fTecnico').value;
  const cat = document.getElementById('fCategoria').value;
  const urg = document.getElementById('fUrgencia').value;
  const busca = document.getElementById('fBusca').value.toLowerCase();
  const rows = document.querySelectorAll('#tabelaChamados tbody tr');
  let count = 0;
  rows.forEach(r => {{
    let show = true;
    if (tec && r.dataset.tecnico !== tec) show = false;
    if (cat && r.dataset.categoria !== cat) show = false;
    if (urg && r.dataset.urgencia !== urg) show = false;
    if (busca && !r.textContent.toLowerCase().includes(busca)) show = false;
    r.style.display = show ? '' : 'none';
    if (show) count++;
  }});
  document.getElementById('rowCount').textContent = count + ' resultados';
}}

function limparFiltros() {{
  document.getElementById('fTecnico').value = '';
  document.getElementById('fCategoria').value = '';
  document.getElementById('fUrgencia').value = '';
  document.getElementById('fBusca').value = '';
  filtrar();
}}

let sortDir = {{}};
function sortTable(col) {{
  const table = document.getElementById('tabelaChamados');
  const tbody = table.tBodies[0];
  const rows = Array.from(tbody.rows);
  sortDir[col] = !sortDir[col];
  const dir = sortDir[col] ? 1 : -1;
  rows.sort((a, b) => {{
    let va = a.cells[col].textContent.trim();
    let vb = b.cells[col].textContent.trim();
    if (col === 7) {{ // Dias - numeric
      va = parseInt(va.replace('d','')) || 0;
      vb = parseInt(vb.replace('d','')) || 0;
      return (va - vb) * dir;
    }}
    return va.localeCompare(vb, 'pt-BR') * dir;
  }});
  rows.forEach(r => tbody.appendChild(r));
}}
</script>

</body>
</html>"""
    return html


# ── MAIN ─────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="Panorama completo TI Infra - Flow 267")
    parser.add_argument("--force", action="store_true", help="Ignorar cache e recoletar")
    args = parser.parse_args()

    if not ZEEV_TOKEN:
        print("[ERRO] ZEEV_TOKEN nao configurado no .env")
        sys.exit(1)

    chamados = None
    if not args.force:
        chamados = usar_cache()

    if chamados is None:
        assignments = coletar_assignments()
        chamados = processar_chamados(assignments)
        salvar_cache(chamados)

    metricas = calcular_metricas(chamados)

    # Salvar JSON
    hoje_str = date.today().strftime("%Y-%m-%d")
    json_path = DIR / "dados" / "panorama_ti_infra.json"
    json_data = {
        "gerado_em": datetime.now().isoformat(),
        "flow_id": FLOW_ID,
        "flow_nome": FLOW_NOME,
        "metricas": metricas,
        "chamados": chamados,
    }
    json_path.write_text(json.dumps(json_data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  [JSON] Dados salvos -> {json_path.name}")

    # Gerar HTML
    html = gerar_html(chamados, metricas)
    html_path = DIR / "relatorios" / f"panorama_ti_infra_{hoje_str}.html"
    html_path.write_text(html, encoding="utf-8")

    print(f"\n{'='*60}")
    print(f"  PANORAMA TI INFRAESTRUTURA — RESUMO")
    print(f"{'='*60}")
    print(f"  Total chamados ativos:  {metricas['total']}")
    print(f"  Media dias em fila:     {metricas.get('avg_dias', 0)}d")
    print(f"  Mediana:                {metricas.get('median_dias', 0)}d")
    print(f"  Max dias:               {metricas.get('max_dias', 0)}d")
    print(f"  Atrasados:              {metricas.get('atrasados', 0)} ({metricas.get('pct_atraso', 0)}%)")
    print(f"  Tecnicos ativos:        {len(metricas.get('por_tecnico', {}))}")
    print(f"")
    print(f"  Por urgencia:")
    for urg, cnt in sorted(metricas.get("por_urgencia", {}).items()):
        print(f"    {urg}: {cnt}")
    print(f"")
    print(f"  [HTML] {html_path}")
    print(f"  [JSON] {json_path}")
    print(f"{'='*60}\n")


if __name__ == "__main__":
    main()
