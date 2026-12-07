---
description: Revisa um Jupyter notebook pra reprodutibilidade e rigor — restart-run-all, estado oculto, seeds, data leakage, lógica que devia virar .py, outputs pesados no git. Uso: /notebook-review <arquivo.ipynb>
argument-hint: [notebook.ipynb]
---

# /notebook-review — Revisão de Notebook

Notebook: **$ARGUMENTS**

Ler o `.ipynb` (é JSON: células em `cells[]`, código em `source`, ordem de execução em `execution_count`). Revisar nos eixos abaixo e entregar uma lista priorizada de correções (não reescrever tudo sem pedir).

## 1. Reprodutibilidade
- **Roda de cima a baixo?** Conferir `execution_count` fora de ordem ou com buracos → sinal de **estado oculto** (variável definida numa célula já apagada/reordenada)
- Imports e config no topo, não espalhados
- **Seeds fixas** (`np.random.seed`, `random_state=`) em tudo que tem aleatoriedade
- Caminhos relativos/config — flaggar path absoluto hardcoded

## 2. Rigor de DS (se houver modelagem)
- **Data leakage**: split ANTES de qualquer `fit`/scaler/encoder; nada de estatística do conjunto inteiro vazando pro treino; sem feature derivada do target
- Baseline simples reportado antes de modelo complexo
- Métrica adequada ao problema (desbalanceio → não usar só accuracy)

## 3. Estrutura & manutenção
- Lógica reutilizável (funções de transform, plots repetidos) deveria sair pra um módulo `.py` em `src/` e ser importada
- Células mortas, variáveis fantasma, prints de debug esquecidos
- Notebook longo demais → sugerir quebrar por seção

## 4. Higiene de git
- **Outputs pesados** salvos no `.ipynb` (imagens base64, DataFrames enormes) → recomendar `nbstripout`/`jupytext` antes de commitar
- Dados/segredos colados em célula

## Entrega
- Tabela priorizada: 🔴 reprodutibilidade/leakage · 🟡 estrutura · 🔵 higiene
- Pros itens 🔴, oferecer o patch da célula específica
- 1 frase: "esse notebook **roda limpo num Restart & Run All**? sim/não/por quê"
