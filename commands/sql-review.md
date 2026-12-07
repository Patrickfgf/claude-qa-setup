---
description: Revisa e otimiza uma query SQL — correção, legibilidade (CTEs), performance e custo (cost-aware p/ BigQuery). Devolve diagnóstico + versão reescrita. Uso: /sql-review <arquivo.sql | cole a query>
argument-hint: [arquivo.sql | query SQL]
---

# /sql-review — Revisão de Query SQL

Query / arquivo: **$ARGUMENTS**

Se for um caminho, ler o arquivo. Se nenhum dialeto for informado, **perguntar** (Postgres / MySQL / SQL Server / BigQuery / DuckDB) — ou inferir e declarar a suposição.

Revisar em **4 eixos**, do mais grave pro cosmético:

## 1. Correção
- Joins que duplicam linhas (fan-out por grão errado) — o maior causador de número errado
- `NULL` em filtros/agregações (`NOT IN` com NULL, `COUNT` vs `COUNT(*)`)
- `GROUP BY` incompleto, `DISTINCT` mascarando duplicata, timezone/cast de data
- Janela (window) com `PARTITION/ORDER` errados

## 2. Legibilidade
- Subqueries aninhadas → **CTEs nomeadas**, uma transformação por CTE
- Aliases claros; nada de `t1`/`t2`; comentar a **intenção**, não a sintaxe
- Listar colunas — nunca `SELECT *` em produção

## 3. Performance
- **Medir antes**: sugerir `EXPLAIN` / `EXPLAIN ANALYZE` e dizer o que olhar (seq scan, spill, sort caro)
- Filtro sargable (índice usável), evitar função na coluna do `WHERE`
- Predicate pushdown, reduzir dados antes do join, materializar intermediário reusado

## 4. Custo (se BigQuery)
- **Custo = bytes lidos.** Filtrar por coluna de **partição/cluster**; `LIMIT` não reduz scan
- Sugerir **dry-run** pra estimar bytes antes de rodar
- Evitar `SELECT *` em tabela larga; materializar CTE pesada reusada

## Entrega
1. **Diagnóstico** em bullets priorizados (🔴 correção / 🟡 perf-custo / 🔵 estilo)
2. **Query reescrita** completa, comentada, no dialeto certo
3. 1 linha de **trade-off** se a reescrita trocar legibilidade por performance (ou vice-versa)

> Se tiver o DuckDB MCP e a query for sobre arquivos locais, dá pra validar a reescrita rodando os dois e comparando o resultado.
