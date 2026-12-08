# Conteúdo de terceiros

| Origem | Licença | Itens |
|---|---|---|
| [superpowers](https://github.com/obra/superpowers) 7.0.2, © 2025 Jesse Vincent | MIT, `LICENSE` dentro de cada skill (vai junto na instalação) | `skills/brainstorming` (com `scripts/`, `visual-companion.md` e `builder-check-prompt.md`) e `skills/writing-plans` |

Só estas duas skills do plugin vieram, então o texto delas foi ajustado onde citava skills que
não vieram. No histórico git, o commit `feat: vendor brainstorming and writing-plans from
superpowers 7.0.2` traz o original, sem mudança, e o seguinte traz só estes ajustes:

- `brainstorming/SKILL.md`: `superpowers:writing-plans` virou `writing-plans` (2 lugares).
- `writing-plans/SKILL.md`: as chamadas a `superpowers:using-git-worktrees`,
  `superpowers:subagent-driven-development` e `superpowers:executing-plans` passaram a valer
  "quando estiver instalada", com o que fazer sem elas (4 lugares).

Escritos para este setup: `install.py`, `scripts/`, `tests/`, `vault-template/` e as skills
`resume` e `end-session`.
