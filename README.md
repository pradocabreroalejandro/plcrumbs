# plcrumbs

Annotate once. Render anything.

plcrumbs is a lightweight annotation framework for PL/SQL. You add minimal breadcrumb comments to your source. Deterministic parsers read those comments and generate whatever you need — instrumented code, business rule graphs, LLM context — without touching the source.

The source is always the single source of truth. Generated artifacts are never edited by hand.

---

## The architecture

```
annotated source  (.pkb / .sql)
    │
    ├── [LOG:*] annotations ──► instrument.py ──► profile-specific builds
    │                                              (debug, otel, otel_debug, custom…)
    │
    └── [BR:*]  annotations ──► br_extractor.py ──► business rule graph + LLM index
```

Two annotation families. Two parsers. Multiple artifacts. All deterministic, all re-runnable, zero LLM cost in the generation step.

---

## Annotation families

### `LOG` — observability

| Annotation | Where | What it marks |
|---|---|---|
| `-- [LOG:trace]` | first line in a function body | entry point — logs name + IN params |
| `-- [LOG:trace]` | last line before RETURN/END | exit point — closes span / logs `<<<` |
| `-- [LOG:debug]` | after `SELECT ... INTO` | captures all INTO variables |
| `-- [LOG:debug]` | after `:=` assignment | captures the assigned variable |

### `BR` — business rules

| Annotation | What it marks |
|---|---|
| `-- [BR:LEAF(entity:attr)]` | decision point (IF / CASE condition) — branches business logic |
| `-- [BR:ASSERT(entity:attr)]` | precondition / postcondition guard — validates input state |
| `-- [BR:EXPR:BEGIN]` … `-- [BR:EXPR:END]` | multi-line block that produces a value |
| `-- [BR:EXPR]` | inline expression that produces / transforms a value (single line) |
| `-- [BR:STATE]` | flow state — flag, sentinel, counter, literal assignment that controls flow |
| `-- [BR:FLOW]` | control transfer — GOTO, label, routing |
| `-- [BR:EXIT]` | early return with a value (mid-flow, not at function end) |
| `-- [BR:CALL:target]` | dynamic call — marks `EXECUTE IMMEDIATE` or indirect invocation |
| `-- [BR:PKGVAR]` | declaration line of a package-level variable that creates lateral coupling between procedures — only whitelisted PKGVARs generate lateral edges |
| `-- [CONFIG:scope:key]` | IN parameter anchored to a config node |
| `-- [BR:TODO]` | unclassified — counted and listed, never graphed |

**Semantic distinction EXPR vs STATE**: `[BR:STATE]` is for assignments of literals or constants that act as flow-control flags (e.g., `v_status := 'OK'`). `[BR:EXPR]` is for computations that transform data (e.g., `v_rate := a / b * 100`). The extractor treats the annotation as authoritative — choose the one that best matches intent.

**When to use ASSERT vs LEAF**: `[BR:ASSERT]` validates input state or preconditions (e.g., `IF param IS NULL`). `[BR:LEAF]` branches actual business logic (e.g., `IF deviation > threshold`). Both produce edges in the graph but ASSERT is visually distinguished.

Breadcrumbs never contain prose. The code is the explanation; the crumb marks where something happens. This keeps annotations honest — the code will contradict a lying crumb immediately.

---

## Instrumentation profiles

`instrument.py` reads profile definitions from `profiles.json`. Each profile specifies how `[LOG:*]` breadcrumbs are replaced with PL/SQL code — no hardcoded logic in Python, no LLM, no guessing.

### Usage

```bash
python instrument.py <profile> <src_file> [--profiles path/to/profiles.json]
```

Output lands in `src/<profile>/`. Generated files are artifacts — never edit them directly.

### Profile structure

Each profile in `profiles.json` has four sections:

| Field | Purpose |
|---|---|
| `trace_entry` | Code emitted at function entry. Array of objects with `line` (static template) and optional `per_param` (emitted once per parameter) |
| `trace_exit` | Code emitted at function exit. Array of objects with `line` |
| `log_vars` | Code emitted per debugged variable. Array of objects with `per_var` |
| `span_decl` | Optional variable declaration added to the DECLARE block |

### Template variables

| Variable | Replaced by |
|---|---|
| `{fn}` | Function name |
| `{p}` | Parameter name |
| `{v}` | Variable name |
| `{params}` | Concatenated parameters, formatted via `param_format` |

### Available profiles

| Profile | trace_entry | trace_exit | log_vars | span_decl |
|---|---|---|---|---|
| `debug` | `DBMS_OUTPUT.PUT_LINE('>>> fn' \|\| params)` | `DBMS_OUTPUT.PUT_LINE('<<< fn')` | `DBMS_OUTPUT.PUT_LINE('v=' \|\| v)` | — |
| `otel` | `PLTelemetry.start_span` + `attr` per param | `PLTelemetry.end_span('OK')` | `PLTelemetry.attr` per var | `l_span_id VARCHAR2(64)` |
| `otel_debug` | both otel + debug entry | both otel + debug exit | both otel + debug vars | `l_span_id VARCHAR2(64)` |
| `custom_logger` | `my_logger.enter` + `my_logger.param` per param | `my_logger.exit` | `INSERT INTO debug_log` per var | `l_logger_ctx VARCHAR2(64)` |

The three original profiles (`debug`, `otel`, `otel_debug`) produce byte-identical output to the previous hardcoded versions.

### Adding a new profile

Just add an entry to `profiles.json` — no Python changes needed. The `custom_logger` profile demonstrates this: it uses a hypothetical `my_logger` package and inserts into a `debug_log` table, all defined in JSON.

```json
"my_profile": {
  "trace_entry": [
    {"line": "my_logger.enter('{fn}');"},
    {"per_param": "my_logger.param('{p}', {p});"}
  ],
  "trace_exit": [
    {"line": "my_logger.exit('{fn}');"}
  ],
  "log_vars": [
    {"per_var": "INSERT INTO debug_log(proc_name, var_name, var_value, logged_at) VALUES ('{fn}', '{v}', {v}, SYSTIMESTAMP);"}
  ],
  "span_decl": "  l_logger_ctx  VARCHAR2(64);"
}
```

---

## Tools

### `instrument.py` — observability generator

Reads `LOG` annotations and writes profile-specific instrumented copies using `profiles.json`.

```bash
python instrument.py <profile> <src_file> [--profiles path/to/profiles.json]

python instrument.py debug      src/pkg_solar_energy.pkb
python instrument.py otel       src/pkg_solar_energy.pkb
python instrument.py otel_debug src/pkg_solar_energy.pkb
python instrument.py custom_logger src/pkg_solar_energy.pkb
```

### `br_extractor.py` — business rule extractor

Reads `BR` and `CONFIG` annotations and extracts a structured rule graph per procedure.

```bash
python br_extractor.py <sql_file> [proc_name ...]

# full package
python br_extractor.py src/pkg_solar_monitor.pkb > br_rules_full.txt

# single procedure
python br_extractor.py src/pkg_solar_monitor.pkb evaluate_plant_health

# graph data for the viewer (deterministic JSON)
python br_extractor.py --json src/pkg_solar_monitor.pkb > graph_data.json
```

Output per procedure:
- IN/OUT parameters
- CONFIG anchors
- LEAF decision points with conditions
- ASSERT pre/post-condition guards
- EXPR blocks (value producers) — multi-line expressions captured fully
- STATE markers
- FLOW transfers (GOTO, label)
- EXIT markers (early returns)
- DYNAMIC CALLS (from `[BR:CALL:]` annotations)
- Outgoing calls (direct + parameterless) — SQL keywords filtered out
- Package-state lateral edges (pkg variables shared across procedures)
- EXCEPTION handler detection
- TODO debt count

The extractor also emits a full edge summary: call graph + lateral dependencies + orphan detection.

### `br_graph_render.py` — graph visualization renderer

Reads `graph_data.json` (from `br_extractor.py --json`) and generates a self-contained interactive graph HTML.

```bash
# render to stdout
python br_graph_render.py graph_data.json > br_graph.html

# render directly to file
python br_graph_render.py graph_data.json -o br_graph.html
```

The renderer is **independent** from the extractor. The only contract is the JSON shape.
No external Python dependencies — the HTML loads D3.js from CDN.

Rendered graph features:
- Node size proportional to total annotations + expression line weight
- Color by role: orchestrator, hub, entry point, standard, empty wrapper, has-exception
- Call edges (solid) and lateral pkg-state edges (dashed, shown per node on click)
- Hover tooltips: LEAF / ASSERT / EXPR / STATE / FLOW / EXIT counts per node
- Exception handler nodes shown with warning color
- Stats panel with LEAF, ASSERT, EXPR, STATE, EXIT, config, exception counts
- Roles auto-computed from call graph topology

### Full pipeline

```bash
# 1. Extract business rules (text output)
python br_extractor.py src/pkg_solar_monitor.pkb > br_rules_full.txt

# 2. Extract graph data (JSON)
python br_extractor.py --json src/pkg_solar_monitor.pkb > graph_data.json

# 3. Render interactive graph (HTML)
python br_graph_render.py graph_data.json -o br_graph.html
```

---

## Example — instrumentation

Source (`src/pkg_solar_energy.pkb`):

```sql
FUNCTION get_panel_strings(p_installation_id IN NUMBER) RETURN CLOB IS
  ...
BEGIN
  -- [LOG:trace]

  SELECT tot_panels, panel_voc_v, panel_isc_a
  INTO   l_tot_panels, l_panel_voc, l_panel_isc  -- [LOG:debug]
  FROM   ...;

  l_string_voc := l_panels_per_str * l_panel_voc;  -- [LOG:debug]

  -- [LOG:trace]
  RETURN l_result;
END;
```

Generated (`src/otel/pkg_solar_energy.pkb`):

```sql
  l_span_id := PLTelemetry.start_span('get_panel_strings');
  PLTelemetry.attr('p_installation_id', p_installation_id);

  SELECT tot_panels, panel_voc_v, panel_isc_a
  INTO   l_tot_panels, l_panel_voc, l_panel_isc
  FROM   ...;
  PLTelemetry.attr('l_tot_panels', l_tot_panels);
  PLTelemetry.attr('l_panel_voc',  l_panel_voc);
  PLTelemetry.attr('l_panel_isc',  l_panel_isc);

  l_string_voc := l_panels_per_str * l_panel_voc;
  PLTelemetry.attr('l_string_voc', l_string_voc);

  PLTelemetry.end_span('OK');
  RETURN l_result;
```

## Example — business rules

Source (`src/pkg_solar_monitor.pkb`):

```sql
IF v_deviation_pct >= v_critical_threshold_pct THEN    -- [BR:FLOW]
    GOTO escalate;                                      -- [BR:FLOW]
ELSIF v_deviation_pct >= v_alarm_threshold_pct THEN     -- [BR:LEAF(alarm:warn_band)]
    v_alarm_severity := 'WARN';                         -- [BR:STATE]
    raise_plant_alarm(p_string_id, 'WARN');
END IF;
```

Extracted:

```
[FLOW]  -> escalate          L177  WHEN v_deviation_pct >= v_critical_threshold_pct
[LEAF]  alarm:warn_band      L180  v_deviation_pct >= v_alarm_threshold_pct
[STATE] v_alarm_severity := 'WARN'   L181
```

---

## Folder structure

```
plcrumbs/
  instrument.py              ← observability generator  (LOG family)
  profiles.json              ← instrumentation profile definitions
  br_extractor.py            ← business rule extractor  (BR family)
  br_graph_render.py         ← graph visualization renderer (reads graph_data.json)
  br_graph.html              ← interactive graph viewer (generated, not edited by hand)
  br_rules_full.txt          ← extractor output (full package)
  graph_data.json            ← graph data for the viewer
  src/
    pkg_solar_energy.pks
    pkg_solar_energy.pkb     ← source of truth (LOG annotations)
    pkg_solar_monitor.pks
    pkg_solar_monitor.pkb    ← source of truth (BR annotations, 8 procedures)
    debug/                   ← generated
    otel/                    ← generated
    otel_debug/              ← generated
    custom_logger/           ← generated
```

---

## Requirements

- Python 3.8+, no external dependencies
- OTel profile requires [PLTelemetry](https://github.com/pradocabreroalejandro/pltelemetry) in the target schema
- Graph viewer requires a browser with JavaScript enabled

---

## Design principles

**The source is always deployable as-is.** Breadcrumbs are valid SQL comments. Remove the generator and the code still compiles and runs — just without instrumentation or graph extraction.

**Generated files are artifacts, not source.** They live in the repo and are committable, but `instrument.py` and `profiles.json` are what you maintain. If an output needs to change, change the source, the generator, or the profile.

**Annotations are falsifiable.** A breadcrumb that lies about what the code does will be contradicted by the code itself. No prose, no paraphrasing — crumbs mark locations, code provides meaning.

**Vocabulary is earned, not reserved.** New annotation types are added when a real case demands them, not speculatively. The current set (8 BR types + 2 LOG types) covers the solar packages in this repo — and has held up on much larger production packages — without needing extension.

**Profiles are externalized.** Instrumentation logic lives in `profiles.json`, not in Python code. Add a new profile by adding a JSON entry — no code changes, no rebuilds.