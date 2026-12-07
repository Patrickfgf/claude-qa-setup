# Conteúdo de terceiros

Itens copiados de projetos open source, com a licença original preservada. A maioria foi
adaptada para rodar sem os plugins, hooks, MCPs e serviços externos dos projetos de origem:
referências a itens ausentes foram removidas ou redirecionadas, ferramentas web saíram do
frontmatter dos agents, e o modelo dos agents passou de Opus para Sonnet (menos o
`architect`). O histórico git mostra cada mudança, a partir do commit
`feat: vendor the curated skills, agents, commands and rules`, que guarda os originais.

| Origem | Licença | Itens |
|---|---|---|
| [everything-claude-code](https://github.com/affaan-m/everything-claude-code) 2.0.0-rc.1, © Affaan Mustafa | MIT, [`everything-claude-code.LICENSE`](everything-claude-code.LICENSE) | a maioria dos `skills/`, os agents `planner`, `architect`, `code-explorer`, `code-reviewer`, `python-reviewer`, `security-reviewer`, `tdd-guide`, `e2e-runner`, `database-reviewer`, `pr-test-analyzer`, `silent-failure-hunter`, os commands `plan`, `code-review`, `python-review`, `test-coverage`, `aside`, os `rules/` e a maior parte de `optional/` |
| [awesome-claude-code-subagents](https://github.com/VoltAgent/awesome-claude-code-subagents), © VoltAgent | MIT, [`awesome-claude-code-subagents.LICENSE`](awesome-claude-code-subagents.LICENSE) | os demais agents de `agents/` e os agents de `optional/data-advanced` e `optional/docker` |
| debug-skill, © Almog Baku | MIT, [`debug-skill.LICENSE`](debug-skill.LICENSE) | `optional/extras/skills/debugging-code` |
| playwright-skill, © TestDino | MIT, `skills/playwright-skill/LICENSE` | `skills/playwright-skill` |
| [anthropics/skills](https://github.com/anthropics/skills) @ `b9e19e6` | Apache-2.0, `skills/webapp-testing/LICENSE.txt` | `skills/webapp-testing` (sem modificações) |

Escritos para este setup: `install.py`, `scripts/`, `tests/`, `config/`, `vault-template/`, os
skills `resume` e `end-session` e os commands `eda`, `sql-review`, `notebook-review`,
`postmortem`, `red` e `why-this`.
