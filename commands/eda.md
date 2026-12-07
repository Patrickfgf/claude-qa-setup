---
description: EDA estruturada de um dataset (CSV/Parquet/JSON/df). Usa o DuckDB MCP (ou pandas/polars) pra reportar schema, grão, nulos, duplicatas, distribuições e qualidade. Uso: /eda <caminho-do-arquivo | descrição do df>
argument-hint: [caminho/arquivo.csv|.parquet | df no notebook | pergunta]
---

# /eda — Análise Exploratória de Dados

Alvo: **$ARGUMENTS**

Fazer uma EDA **defensiva e estruturada**. Não assumir qual é a variável-alvo nem o objetivo de negócio — se não estiver claro no pedido, **perguntar** antes de tirar conclusões.

## 0. Identificar a fonte
- Caminho de arquivo (`.csv` / `.parquet` / `.json` / `.duckdb`) → preferir o **DuckDB MCP** (lê direto do disco, eficiente em arquivo grande): `read_csv_auto(...)`, `read_parquet(...)`.
- DataFrame já carregado no notebook → usar pandas/polars no kernel.
- Pasta → listar arquivos e perguntar qual (ou fazer overview de cada).
- Se o DuckDB MCP não estiver disponível, cair pra um script Python (pandas/polars) — **não carregar arquivo gigante inteiro**; amostrar/agregar via SQL ou `LazyFrame` antes.

## 1. Visão geral
Formato (linhas × colunas), tamanho em disco, fonte. Mostrar `LIMIT 5` de amostra real.

## 2. Schema & tipos
Listar colunas + dtype. **Sinalizar dtypes suspeitos**: `object`/string que deveria ser numérico ou data; inteiro que é na verdade categórico/ID; datetime sem timezone.

## 3. Grão (grain)
Qual coluna (ou combinação) identifica uma linha? Checar **unicidade da chave** e **duplicatas** de linha inteira. Declarar explicitamente: "1 linha = ...".

## 4. Missingness
% de nulos por coluna (ordenado). Sinalizar colunas quase-vazias e padrões de nulo correlacionados.

## 5. Numéricas
Por coluna: count, min, max, mean, median, std, p01/p25/p75/p99. **Outliers** por IQR. Sinalizar zeros/negativos suspeitos e colunas constantes.

## 6. Categóricas / texto
Cardinalidade, top-10 valores + % do total. Sinalizar alta cardinalidade (possível ID), espaços/casing inconsistentes, typos, encoding.

## 7. Datas/tempo
Range (min→max), granularidade, gaps, sazonalidade óbvia, datas futuras/inválidas.

## 8. Sinais de qualidade (resumo)
Duplicatas, colunas constantes, vazamento óbvio entre colunas, unidades misturadas, chaves órfãs (se houver relação).

## 9. Próximos passos
3–5 direções de análise concretas conectadas ao provável objetivo + **perguntas** pra fechar o escopo (target? período? grão de análise? definição da métrica?).

> Tier 1 aprendizado: nomear cada técnica usada (ex: "IQR pra outlier", "anti-join pra órfão") em 1 linha. Não escrever um relatório gigante — ir em tabelas curtas e objetivas.
