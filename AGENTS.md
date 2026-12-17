# AGENTS.md

## What this repo is

- **Design archive, not a runnable game.** The only project content is five `chat/*.txt` exports (~25k lines). There is no `main.py`, no `requirements.txt`, no configs, no tests, no docs, and no git history.
- The exports contain draft code, YAML, and SVG. They are **source material, not installed truth**: revisions conflict, and the code skeleton does not run.
- Never edit `chat/`. Extract to a staging directory first, review the mapping, then normalize into the target pack. Do not paste whole exports into context — grep and read slices.
- Do not invent run/build/test commands or claim a suite passed. Nothing is executable yet.

## Source map

| File | Contents | Watch out |
|---|---|---|
| `chat-Fallout Adventure pre-work.txt` | Concept, stage roadmap, mechanics, data schemas, system prompt | Early conceptual numbers are superseded; use the latest explicit decision |
| `chat-Fallout Adventure Game Start.txt` | Architecture, current configs, engine skeleton, `id_aliases.yaml`, final D1–D10 audit | Code is a draft; the last message contains the terminal/death patches that were **not applied** |
| `chat-Diamond City Sublocations.txt` | 49-location list, 5 location YAML drafts, SVG iterations | Header/table says "38" — wrong; SVGs are draft art, not runtime assets |
| `chat-Карточки NPC Даймонд-сити.txt` | 66 persona YAML blocks = 54 unique characters; revised main/key cards; robots | 7 blocks are invalid YAML; cards lack IDs, schedules, and `sells` |
| `chat-Предметы Fallout для игры.txt` | Item schema, 12 reference cards, legality/outfit/rarity decisions | Old IDs and `spine`/positive-effect conventions; not runtime cards |

## Fixed decisions

- **Stack:** Python 3.11 + venv, `pygame-ce`, Pydantic v2, PyYAML, `cairosvg` with a placeholder fallback. Desktop only; no web server, no Telegram, **no uv**.
- **Truth:** files/YAML are the source of truth. The Engine is the only writer; the LLM later only proposes JSON intents. No game without an LLM at Stage 3+; sprint 1 is deterministic and has no LLM calls.
- **Tuning:** every tunable number lives in YAML. No hardcoded constants. Change balance only after a playtest run.
- **IDs:** namespaced `base_dc:...`. `id_aliases.yaml` is offline authoring tooling and must never be loaded by the game.
- **Content separation:** static location description is separate from dynamic overlays (NPC presence, broken doors). Schedules live only in NPC cards; presence is computed from time.
- **Sprint 1:** 4 locations (`loc_publick_occurrences`, `loc_market_square`, `loc_takahashi_noodles`, `loc_dugout_inn`), 6 NPCs (Nat, Takahashi, Vadim, Yefim, Scarlett, Travis). LLM, dice, quests, ledger, factions, combat, saves, containers, encumbrance, addiction, and temporary SPECIAL effects are gated off. Colonial Taphouse is the optional fifth location, not part of the first gate.
- **Start state:** 2285-10-15 08:00, Publick Occurrences. Nat is **12**. Core strength 100; hunger 20; thirst 15; fatigue 10; health 100; 200 caps. Printing press broken; Home Plate not owned.
- **Death is terminal:** commit state immediately, never roll it back. Later game intents are rejected with `session_ended`; the app shows an epilogue, dumps the log, and closes the session.
- **Sprint 1 persistence:** in-memory Pydantic `GameState` + append-only JSONL. No SQLite and no saves yet.

## Canon locks

- Nat is alive and must stay protected. She is 12; never sexualize her.
- The mayor's synth identity is not exposed before 2287.
- Henry Cooke and Erl are alive. Travis remains insecure until 2287. The ban happens in October 2287.
- NSFW/adult content is allowed for adults when it serves the story; do not let it override the locks above.

## Known traps in the exports

- **Location count:** the list contains **49 unique IDs**, not 38. `loc_scienc_center` is a typo for the canonical `loc_science_center`.
- **Location schema:** drafts use `type: building`, `travel_time: instant|short`, and keep `npcs_present`, schedules, containers, and item spawns inside the location. Runtime schema is interior/exterior/room/stall, `travel_time_min`, and static data only.
- **Graph:** the Market has no exit to Takahashi, while Takahashi exits to the Market. Validate reciprocity. Direct interior-to-interior shortcuts also exist and may need pruning.
- **Continuity:** the Market still contains Takahashi's stall and Shen's water tank, despite the decisions that Takahashi is an interior and water is at the reservoir. Fix description, overlays, and SVG together.
- **NPC cards:** no `id`, `schedule`, or `sells` fields. Nat is written as 14, not 12. "Бобровски" must become an alias of Vadim Bobrov, not his canonical name. The 7 invalid YAML blocks fail on unquoted commas/parentheses in `nickname`/`values`.
- **Items:** the manifest lists 10 items, but only 3 resolve as-is. Canonical cards are missing or exist under old IDs (`item_10mm_pistol`, `item_piper_coat_canonical`, `item_notepad_half_full`, `item_pen`). `item_clothes_hat_newsboy` has no card. `Engine.create()` currently fails on the starting kit.
- **Item effects:** cards use `item_id`, `spine`, positive `hunger`/`thirst`, and `special_temp`. Runtime needs `id`, `core_strength`, signed need deltas, and deferred temporary effects.
- **Core defects:** D1–D10 (death rollback, post-death charges, missing terminal fields, stale exits, false isolation drain, ignored JSONL flag, empty macro, travel/UI mismatch, hygiene) are documented but not fixed. Also: hardcoded season in `GameClock`, duplicated `manifest.sprint_scope` vs `settings.sprint.locations`, and the event-log dump can overwrite the live log.
- **Stale numbers:** 40 starting caps, noodles 8, beer 12 are old. Current: **200 caps, noodles 25, beer 15**.
- **SVG:** Publick, Takahashi, and Colonial are accepted; Market needs a redraw and Dugout was mid-repair. Deliver SVG, never HTML. Interiors are first-person, no window views, no animation, no dynamic NPC overlays; night is a filter only. Use the edition-5 numeric checklist from the Sublocations chat.

## Before implementing

- Freeze a short docs set first: decisions, schema conventions, sprint scope, SVG rules, source map, full location registry. Do not code against raw chat snippets.
- Extract with an explicit source-mapped report (file + message + block); mark accepted/superseded/draft. Normalize aliases, IDs, signs, types, exits, schedules, and container placement before runtime.
- Planned target layout: `config/`, `engine/`, `parser/`, `ui/`, `data/packs/base_dc/`, `tools/`, `tests/`. Single sources: `settings.sprint.locations` for active locations, `characters.yaml` for schedules, `manifest.provides` for pack inventory; aliases only in `tools/`.
- Build the 4-location slice with strict closed-world validation **for the active slice only**. Prune dead item/price/location references instead of authoring unused content.
- Run the headless acceptance before the UI: wake/look → talk to Nat → Market → Takahashi (robot, noodles) → Market → Dugout → Vadim/"Бобровски"/beer → wait until 18:00 → home; Nat must be present again.
- UI is text-command only: no clickable action zones. Show the SVG scene, static description, dynamic present-NPC/exits panel, status column, dialogue area, input, pause, and terminal state.
- Stop iterating SVG until the core acceptance is green. Use placeholders for provisional art rather than blocking the run.

## Not yet frozen — confirm before encoding

- Exact full-pack location count/merges: 49 listed vs the "38" claim.
- Sprint item set: manifest says 10; 7 are unresolved/missing. Prefer only items reachable via the starting kit or active vendors.
- Whether rich persona cards are split from runtime cards, and the final location graph shape.
- Whether Colonial enters sprint 1 or the first expansion.

## Interaction style

- Answer in Russian, direct and compact. Do not use questionnaires for decisions already recorded; search `chat/` first.
- If sources conflict, prefer the latest explicit user decision and the final Game Start audit, and record the resolution in docs.
- Do not write gameplay code until the concept and data contract are fixed and the user confirms the slice.
