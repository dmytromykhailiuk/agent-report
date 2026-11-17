# Render contract: payload injected into `assets/report.html`

`assets/report.html` is a single self-contained page (vanilla JS, no network). It contains the literal

```js
const DATA = /*__DATA__*/null;
```

`render` replaces `/*__DATA__*/null` (exactly once) with the JSON payload below, serialized with
`json.dumps(payload, ensure_ascii=False, separators=(",", ":"))` and then every `<` replaced by `<`, so no data can
close the `<script>` element. `assets/preview.py` contains a reference `inject()` and `build_payload()` that `render.py`
may copy.

## Payload

```
{
  "facts":      facts.json,                 # narrative-schema.md section 3
  "evidence":   evidence.json,              # section 2.2
  "narrative":  narrative.json,             # section 4, soft errors already removed by render
  "validation": validation.json | null,
  "meta": {
    "version":        str,                  # agent-report version
    "writer_model":   str | null,           # e.g. "opus"
    "generated_at":   ISO-8601,
    "report_md_path": str | null,           # absolute path of report.md
    "report_dir":     str | null,
    "patch_paths":    {rk: absolute path of diff/<rk>.patch},
    "screenshots":    {qa screenshot id: "data:image/...;base64,..."}   # optional, total <= 3 MB
  },
  "lang":     "en" | "uk",
  "labels":   reportlib.i18n.labels(lang),  # every UI string; the page shows the key when one is missing
  "markdown": str                           # optional: report.md text, enables the "Copy Markdown" button
}
```

`validation` fields the page reads (all optional): `ok` (bool), `incomplete` (bool), `refs_checked` (int),
`refs_dropped` (int), `soft` (list of `{section, path, code, message}`). The banner "Explanation incomplete" shows when
`incomplete` is true or `ok` is false. Dropped items are listed in the footer.

## What the page does with it

- **Sections** (hidden when empty, nav entry hidden with them): header + KPIs, TL;DR, context, task, flow (>= 3 nodes),
  decisions, changes, investigation (for `investigation|debug`; placed before changes, which disappears when there is no
  diff), verification, result, risks, time & cost, retro, footer.
- **Evidence chips**: every `refs` id becomes a chip. Tooltip text = `evidence[id].label` + `excerpt` + `ts`; `line:` ids
  are described from `facts`. Click jumps to the element that renders that fact and highlights it for 2 s; folded hunks,
  collapsed cards, closed `<details>` and decision filters are opened first. `evidence[id].target` is not used: the page
  locates targets by id (prompt cards `p:`, question blocks `q:`, plan `plan:`, notes log `d:`, criteria rows `ac:`, file
  cards `file:`, diff rows `hunk:`/`line:`, findings `f:` (diff first, else the attempt), QA rows `qa:`, runs/attempts
  `run:`, agent tree `ag:` and `cost:agent/*`, cost tiles/model rows `cost:*`).
- **Changes**: files in `narrative.changes.reading_order` (toggle to path order), each with the `why` callout, unified
  diff (split view at >= 1400 px when the file has both additions and removals), AI comments placed after the last line
  of their `line:` range or at the top of their `hunk:`, and reviewer findings (`facts.verification.runs[].attempts[]
  .findings[]` with `file`+`line`, matched to the run's `repo`) after the new-side line; findings outside any hunk are
  shown at the top of the file. Hunks listed in `trivial_hunks` and not commented are folded under
  "obvious change: <reason>". Files of class `generated|lock|vendored|binary` and files in `changes.groups` go to the
  "Other changes" card (diff inline when <= 400 lines, else the patch path).
- **Coverage** in the footer = hunks of non-grouped files that carry a comment or a trivial entry / all such hunks.
- Text is always inserted with `textContent`; backtick spans in narrative text render as `<code>`. No `innerHTML`.
- Browser storage (theme, diff view, file order) is wrapped in `try/catch`; the page works without it.

## Preview

```
python3 skills/agent-report/assets/preview.py <facts.json> <narrative.json> [--lang uk] [--out file.html]
```

Reads `evidence.json`, `validation.json` and `report.md` next to `facts.json` when present (or `--evidence`,
`--validation`, `--markdown`) and prints the absolute output path last. The rich fixture lives in
`tests/fixtures/report/`.
