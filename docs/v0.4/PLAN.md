# TeckGrow Private AI v0.4: agents you can configure, and an agent signature others can build to

Status: Phase 1 built on 28 Dec 2026 as tool v0.4.0 with finance-india 0.4.0, and published (see
"Phase 1: what was built" below). Phase 2 started on 2 Jan 2027 with Gmail (see "Phase 2: progress").
Phases 3–4 not started. Mockup: [mockup.html](mockup.html) (open it in a browser).

## Goal

1. A clean Agents screen: what each agent is, whether it's ready, and one click to fix what isn't.
2. Each agent has a configuration page. For every kind of data it needs, you choose where that data
   comes from: a folder, Zerodha's MCP, later Gmail or an API.
3. One published agent signature (manifest v2) and a shared catalogue of data types, so other
   developers can write independent agents that run next to ours without knowing about each other.

## What's wrong today (from screenshots of the current UI)

| Problem | Where | Fix in v0.4 |
|---|---|---|
| The upload box is the biggest thing on the Agents screen; your agents come second | Agents | "Add an agent" becomes a button that opens a drawer |
| Status says "DATA NOT CONFIRMED" (jargon, and the chip renders with a stray bracket) | Agents | Three states in plain words: Ready · Check data · Needs data |
| You can't see what data an agent needs, or which of it is missing | Agents | Each card lists its data needs, filled or empty |
| The agent page is one 3,600 px scroll: four consent cards of seven rows and four buttons each, then the data tables, then permissions | Agent | Tabs: Overview · Data · Settings · Activity. Consent details live on the source, not repeated per agent |
| Sources show folder paths, file patterns and record type ids (`sip_purchases`) | Agent | Show the source by name and kind (Folder, MCP); details behind "Manage" |
| The same bank source appears on four agents' pages, with its own buttons on each | Agent | One Sources screen; each agent shows "also used by 3 agents" |
| Every source feeds every agent that needs its data; you can't choose | Core | Bindings: per agent and per kind of data, the sources it uses (default: all) |
| Narrow column and small grey text on a wide screen | All | Wider layout, 15 px body, clear contrast, consistent cards |

## Principles (unchanged, now visible)

- Agents ask for kinds of data, never for sources. Connectors bring data in. Your consent sits between.
- Everything is read-only, every source expires, and revoking deletes its records.
- An agent declares what it may do (network, large model, acting), and the app enforces it.
- No connector ever asks for a bank or broker password.

---

## Phase 1: signature, bindings and the new screens (v0.4.0, ~2 weeks)

Nothing new reaches outside the machine in this phase. It reuses today's folder and MCP connectors.

### 1.1 Data type catalogue

- New `tgagent/types/` with one JSON Schema per type, versioned: `finance.transaction/1`,
  `finance.account/1`, `finance.holding/1`, `finance.sip_purchase/1`, `finance.asset/1`,
  `finance.liability/1`, `finance.policy/1`, `person.profile/1`, `research.note/1`.
  Each has a plain name and description for the UI ("Transactions", "Bank balances").
- `types.py`: `load()`, `label(type)`, `validate(type, record) -> list[str]`.
- Map today's short ids to the new ones (`transactions` → `finance.transaction/1`), so 0.3
  packages keep working.
- Records are validated when a source is read. Invalid records are kept out and counted, and the
  source shows "3 rows skipped" with the reason.

**Done when:** every record in the finance-india sample validates; a deliberately broken row is
skipped and reported, not passed to agents; `pytest` covers the old-id mapping.

### 1.2 Manifest v2 (the agent signature)

- An agent entry gains:
  - `needs`: objects `{type, required, purpose}`. A plain string still means required, with
    no purpose.
  - `settings`: typed fields (`choice`, `number`, `text`, `toggle`) with defaults.
  - `answers`: intents, as today.
  - `permissions`: `{network: "none" | [hosts], large_model, act: "never"}`.
  - Optional `icon`, `color` and `example_questions`.
- `packages.validate()` checks v2 and accepts v1. `min_core` for v2 packages is `0.4.0`.
- `BaseAgent` gets `self.settings` (the values you chose, defaults applied).
- `AUTHORING.md` in the agents repo is rewritten around the v2 signature, with the mockup's
  example.

**Done when:** finance-india 0.4.0 ships in v2 with purposes and settings; a v1 package (0.3.0) still
installs and answers. (As built: settings on Insurance, no research slot; see below.)

### 1.3 Bindings: which sources feed which agent

- New `bindings.json` in the data folder: `{agent_id: {type: "all" | [connection_ids]}}`.
  A missing entry means "all", which is today's behaviour.
- `records.load()` filters by bindings. `ready_agents()` uses required needs only: an agent is
  ready when every required slot has at least one live, bound source.
- A new source is added to every agent that needs its types unless you untick them in the
  consent step.
- Every binding change goes into the audit log.

**Done when:** unbinding the CAS from Tax removes CAS holdings from Tax's answers and nowhere
else; an agent missing a required slot shows "Needs data" and isn't offered by the orchestrator;
existing installs behave exactly as before with no bindings file.

### 1.4 API changes (`ui/server.py`)

| Endpoint | Change |
|---|---|
| `GET /api/state` | Adds per agent: `status` (ready / check / needs), `slots` [{type, label, required, purpose, sources: [{id, label, kind, fresh, shared_with}]}], `settings`, `permissions`, `signed`. Adds top-level `sources` with `feeds` |
| `POST /api/bindings` | `{agent, type, sources}` |
| `POST /api/agents/settings` | `{agent, values}`, validated against the manifest |
| `GET /api/sources/options?type=` | The installed connectors that provide the type, grouped by kind, with their network hosts |
| Existing source endpoints | Unchanged; the consent step gains `agents` (which agents to bind) |

### 1.5 The new screens (rewrite of the Agents parts of `app.js` and `style.css`)

Follow the mockup exactly. Screen by screen:

1. **Agents.** Header with "+ Add an agent". A three-column grid of cards: icon, name, author and
   verified tick, status pill, one-line description, data-need chips (filled, missing, optional),
   and a footer with freshness and one action (Ask, Review or Set up).
2. **Agent page.** Header: icon, name, status, "TeckGrow ✓ signed · finance-india 0.4.0 · no internet ·
   never acts", and an Ask button. Tabs:
   - **Overview:** key facts, example questions you can click, recent answers.
   - **Data:** one row per need: name, required or optional, purpose, its sources (kind badge,
     name, freshness, "also used by N agents") and "+ Add source". Side cards: "Before you rely
     on it" (Check the data opens today's snapshot review in a drawer) and "What it may do".
   - **Settings:** a form built from the manifest.
   - **Activity:** this agent's entries from the audit log.
3. **Add a source drawer.** Step 1 lists only the connectors that provide that kind of data,
   each with what it reads and its internet access. Step 2: where (folder picker, MCP sign-in).
   Step 3: one consent summary (sees, read only, for which agents, until, revoke).
4. **Sources screen**, a new sidebar item. One table: source, how it arrives, what it brings
   in, which agents it feeds, last read, consent until, Manage. Manage opens a drawer with
   today's actions: read now, open the folder, extend, revoke.
5. **Add an agent drawer.** Today's upload and review, moved into a drawer.

Rules for the build: one stylesheet; 15 px body text and 13 px minimum; contrast at least 4.5:1;
no technical ids on screen (use type labels); every action reachable by keyboard; works from
1280 px wide down to a 390 px phone.

**Done when:** screenshots of the five screens match the mockup; a person can connect the sample
data, unbind a source from one agent and change a setting without leaving the Agents and Sources
screens; the Playwright smoke test below passes.

### 1.6 Tests

- Unit: types and the old-id mapping, the v2 validator, the v1 fallback, bindings filtering,
  required-slot readiness, settings validation.
- Integration: sample package with bindings; answers unchanged with no bindings file.
- UI smoke test (Playwright with the installed Chrome, against the dev data folder): open
  Agents → open Portfolio → Data tab → unbind a source → check that Tax still has it → change a
  setting → reload and see it kept. Saves screenshots for review.
- Routing check and full self-test pass on GPU and NPU.

### 1.7 Release

- Tool v0.4.0 and finance-india 0.4.0, the version number fixed in `pyproject.toml` (it still
  says 0.1.0).
- README, the try-it article's screen tour and `AUTHORING.md` updated with the new screenshots.
- An update path for existing installs: re-run `install.ps1`; bindings start as "all".

---

### Phase 1: what was built, and where it differs from the plan above

Built as planned: the type catalogue (`tgagent/datatypes/`, ten types including `research.note/1`)
with the check on every read; manifest v2 in `packages.validate()` with 0.3 manifests still working;
bindings and settings (`tgagent/agent_config.py`, `bindings.json`, `agent-settings.json`); the state
fields and the `/api/bindings` and `/api/agents/settings` endpoints; the five screens; the tests.

Different from the plan:
- **No research slot on Portfolio.** No installed connector brings in research notes yet, so the slot
  could never be filled and "+ Add source" would lead nowhere. The type exists; the worked example in
  Phase 3 (3.6) is where it gets a connector and an agent.
- **Insurance has the settings, not Portfolio.** Its two rules of thumb (years of take-home pay for
  life cover, and the health cover floor) were already constants in its code; they are now settings.
  A `risk_profile` setting on Portfolio would have changed nothing, since no calculation uses one.
- **Which connectors can bring in a kind of data** is worked out in the browser from the state it
  already has, so there's no `/api/sources/options` endpoint.
- **No "signed" tick.** Packages aren't signed until Phase 3 (3.4), so the screens show the author and
  version only; the package's SHA-256 is under "What it may do".
- **"No internet of its own"** is shown as the agent's declaration. It isn't enforced until each agent
  runs in its own process (Phase 4).
- **Required data:** an agent is ready when every required kind of data has a source. Where a manifest
  marks none as required (Tax, and every 0.3 manifest), any one kind with records is enough, as before.
- **Adding a folder source reads it straight away**, unless the connector needs something typed in
  first (the CAS password); then its Manage panel opens.

Checks run: 55 tool tests (11 new for v0.4, plus a Playwright click-through of Agents → Data → Choose
→ Settings → Sources) and 38 agents-repo tests pass; the full self-test passed 24 of 24 with the real
small model on the GPU. Routing code didn't change, so the NPU routing check wasn't repeated.

Done from 1.7 on 28 Dec 2026: the try-it article's screen tour on teckgrow.com, the tool pushed, the
finance-india 0.4.0 release on GitHub, and the installed copy updated.

## Phase 2: more ways for data to arrive (v0.5, ~2–3 weeks)

| Task | Detail | Done when |
|---|---|---|
| 2.1 Split transport from parser | A connector becomes a parser (`detect`, `parse`) plus the transports it accepts. Folder and MCP become transports. Bank parsers don't change | Same sample results through the new path; 0.4 packages still load |
| 2.2 Email transport (Gmail) | Read-only OAuth scope, limited to a search you approve (sender and subject). Attachments go to the same parsers. Token in Windows Credential Manager. Claude Code and Codex never see mail (existing rule) | A bank statement emailed to a test inbox is read by the existing parser; revoking deletes the token and its records |
| 2.3 API transport | API key or OAuth in Credential Manager; an endpoint allow-list in the manifest, enforced; GET only. First example: Kite Connect holdings, tested only against a fake server | Calls outside the allow-list are refused before sending; tests use only a fake server |
| 2.4 Settings forms everywhere | Agent and connector settings from the manifest | — |

### Phase 2: progress

Order chosen on 2 Jan 2027: Gmail first, then the API transport.

- **2.1 (the part Gmail needs): done.** A source now has a transport (`folder`, `gmail` or `mcp`;
  sources made by 0.4 have only a kind and still work). Folder and Gmail sources hand files to the
  same parser through `connections.read_files`. A file connector accepts Gmail when its manifest
  has an `email` block (suggested senders, attachment pattern, how many of the newest emails, how
  many days back). finance-india 0.5.0 needs core 0.5 (`min_core` 0.5.0), because core 0.4 refuses
  its new `api` connector.
- **2.2 Gmail: built, tested against a fake Google only** (`tgagent/gmail.py`, `tests/test_gmail.py`,
  `tests/fake_gmail.py`, and a browser click-through in `tests/test_ui_smoke.py`). Setup has a
  Gmail card; Add a source offers "Emails in Gmail" for the CAS connector.
- **Different from the plan:** the sign-in is stored encrypted with the DPAPI-protected store key,
  like MCP sign-ins, not in Windows Credential Manager: the protection is the same (this Windows
  user on this PC) and it keeps one way of storing secrets. You bring your own Google OAuth client
  (Desktop app): a published TeckGrow client would need Google's verification and a security
  assessment for the `gmail.readonly` scope.
- **2.3 API transport: built, tested against a fake Kite Connect server only** (`tgagent/api_link.py`,
  `tests/test_kite_api.py`, `tests/fake_kite_api.py`). A connector of kind `api` declares its https
  base, hosts, sign-in type (`header-key` or `kite-connect`) and the paths and query values it may
  read; its code gets only a checked `get()`. Keys are typed into Add a source and stored
  encrypted (DPAPI store key, as above). finance-india 0.5.0 adds "Zerodha Kite (Kite Connect
  API)" next to the MCP connector; both share `kite_rows.py`, so they bring in the same records.
- **Real CAS statements: built on casparser 1.5.1 (MIT), tested on made-up data only.** finance-india
  0.5.0 requires `casparser>=1.5.1,<2` and reads CAMS/KFintech statements (schemes, SIP purchases)
  and NSDL/CDSL demat statements (shares, funds, bonds, NPS). casparser refuses any PDF that isn't
  the issuer's original, so no made-up PDF can test it: `tests/test_cas_real.py` in the agents repo
  gives the connector made-up data in casparser's own models, and checks that the real casparser
  turns down the made-up sample (which the sample reader, `cas_sample.py`, then reads). Schemes that
  casparser says don't reconcile are kept with a `check` note (new optional field in
  `finance.holding/1`); a connector can also return `_warnings`, which core 0.5 shows with the
  source's status.
- **Remembered statement passwords (core 0.5):** a secret refresh option marked `remember` can be
  kept encrypted per source (`oauth/src-<id>.enc`, DPAPI store key), only once it has opened a
  file; `several` keeps up to five, tried in turn (the connector gets `_tries` and reports
  `_worked`). Deleted by Forget or when the source is removed. The CAS connector uses it: NSDL and
  CDSL open with the PAN, CAMS and KFintech with the password chosen on their request form.
- **Not done yet:** a sign-in to a real Gmail inbox or a real Kite Connect app (both need your own
  app), reading a real CAS on your PC, and 2.4.

## Phase 3: developer kit (v0.6, ~2 weeks)

| Task | Detail |
|---|---|
| 3.1 `tgagent new agent` | Scaffolds manifest v2, the agent class, test data for each needed type, and a self-test |
| 3.2 `tgagent dev <folder>` | Live reload in the running app |
| 3.3 `tgagent verify` | Conformance: valid manifest, reads only declared types, no network imports when it declared none, masking works, self-test passes |
| 3.4 Signing | Packages signed by their author; the card shows verified or not |
| 3.5 Types repo | `teckgrow-types` published separately, versioned, with the JSON Schemas |
| 3.6 Worked example | An independent "Research digest" package with a placeholder vendor MCP, using `research.note/1` and `finance.holding/1` from other packages |

## Phase 4: further ahead

- Each agent in its own process with no network unless declared. Today agents run inside the
  app's process, so "no internet" is checked, not enforced by isolation; the UI must not claim more.
- Event watching: new data triggers an agent's watch rules ("your SIP didn't go through").
- Answers that combine facts from two agents.
- Account Aggregator through a licensed partner.

## Out of scope for v0.4

Gmail, APIs, signing, sandboxing, Mac and Arm. No connector that takes a bank or broker password, ever.

## Decisions needed

1. ~~Phase 2 order~~: Gmail first (decided 2 Jan 2027).
2. Types catalogue: in the agents repo, or a separate public repo? (Recommended: separate, from Phase 3.)
3. ~~Ship Phase 1 as tool v0.4.0 with finance-india 0.4.0?~~ Yes, shipped 28 Dec 2026.

## Order of work for Phase 1

1. Types and mapping (1.1) → 2. Manifest v2 and validator (1.2) → 3. Bindings (1.3) →
4. API (1.4) → 5. Screens (1.5), Agents, then Agent, then drawer, then Sources →
6. Tests (1.6) → 7. finance-india 0.4.0 → 8. Release (1.7).
Each step lands as its own commit with its tests passing.
