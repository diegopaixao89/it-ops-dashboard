# IT Operations Dashboard — Zeev BPM Monitoring

Monitoramento de chamados de TI em tempo real com dois modos complementares: visão **semanal** histórica e **comparativo diário** (snapshot manhã vs. fim de expediente). Gera relatórios HTML prontos para apresentar à equipe e gestores.

**Stack:** Python 3.13 · Zeev REST API · HTML/CSS reports

---

## Funcionalidades

### Dashboard Semanal
- Evolução semana a semana: abertos, fechados, backlog acumulado
- Agrupado por flow (TI Infra, P&C, Compras, Ticket Raiz)
- Cache inteligente (TTL 1h) para não sobrecarregar a API
- Saída: HTML interativo com gráficos

### Comparativo Diário
- Snapshot matinal e vespertino via API
- Relatório mostra o que a equipe fez durante o dia:
  - Chamados resolvidos (saíram da fila ativa)
  - Novos abertos
  - Mudanças de etapa (avanços/recuos)
  - Críticos: >30 dias sem resolução
  - Sem movimentação no dia

---

## Estrutura

```
.
├── gerar_dashboard_semanal.py     # Dashboard histórico semanal
├── comparativo_diario.py          # Comparativo manhã vs tarde
├── SNAPSHOT_MANHA.bat             # Atalho: snapshot início do dia
├── COMPARATIVO_FIM_DIA.bat        # Atalho: snapshot + relatório fim do dia
├── .env.example                   # Template de variáveis
├── dados/
│   ├── cache_semanal.json         # Cache com TTL (gerado automaticamente)
│   ├── historico_fechamentos.json # Histórico acumulado
│   └── snapshots/
│       ├── YYYY-MM-DD_manha.json
│       └── YYYY-MM-DD_tarde.json
└── relatorios/
    ├── dashboard_semanal_*.html
    └── comparativo_YYYY-MM-DD.html
```

---

## Como configurar

```bash
pip install requests python-dotenv

cp .env.example .env
# Preencher ZEEV_URL e ZEEV_TOKEN
```

---

## Como usar

```bash
# Dashboard semanal
python gerar_dashboard_semanal.py           # usa cache (TTL 1h)
python gerar_dashboard_semanal.py --force   # força re-coleta da API

# Comparativo diário — fluxo recomendado
python comparativo_diario.py --turno manha  # início do expediente
python comparativo_diario.py --turno tarde  # fim do expediente + relatório

# Comparar snapshots específicos
python comparativo_diario.py --comparar dados/snapshots/A.json dados/snapshots/B.json
```

---

## Flows monitorados

| Flow | Categoria |
|---|---|
| TI Infraestrutura | Chamados de suporte de TI |
| TI Infra e Sistemas | Sistemas internos |
| P&C Admissão | Recursos Humanos |
| P&C Desligamento | Recursos Humanos |
| Ticket Raiz | Processos internos |
| Compras | Operações |

---

## Dependências

```
requests
python-dotenv
```
