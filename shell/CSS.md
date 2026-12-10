# Shell CSS contract

Every screen is one plain HTML structure. Two profiles restyle it. Pick one with `<html data-profile="phone">` or `<html data-profile="eink">`. The shell stores the choice in localStorage and sets the attribute before first paint.

Load all three files on every page, in this order:

    <link rel="stylesheet" href="/shell/css/base.css">
    <link rel="stylesheet" href="/shell/css/phone.css">
    <link rel="stylesheet" href="/shell/css/eink.css">

`phone.css` and `eink.css` only apply under their own `data-profile`. No fonts or images are downloaded. No third-party code.

Apps use only the classes below. Do not add per-app colors or hard-code a number of categories.

| Class / attribute | Use |
|---|---|
| `.screen` | page column, centered, padded |
| `.bar` | top bar with border |
| `.stack`, `.row` | vertical spacing; wrapped horizontal group |
| `.muted`, `.hidden` | dimmed text; display none |
| `.btn`, `.btn.primary` | button; primary is the main action |
| `.field` | input, textarea, select |
| `.chip` + `aria-pressed` | tag or category toggle |
| `.progress`, `.status` | "question 3 of 14"; "saved on the Mini" |
| `.board` > `.section` | task board; one section per category, any count, grid auto-fits |
| `.card[data-type]` | task. Types: `planning`, `work`, `sprint`, `recurring`, `purchase`. Put `<span class="glyph"></span>` first inside it |
| `.agent-box` > `.agent-label` | agent-written text. Always boxed and labeled with model and date |
| `.sheet` | Seance bottom sheet (use the `hidden` attribute to close) |

## Task types

| Type | Phone (sticky note) | E-ink |
|---|---|---|
| planning | green | ◇ dashed border |
| work | yellow | □ solid border |
| sprint | orange | ▣ double border |
| recurring | purple | ↻ dotted border |
| purchase | pink | solid border |

Color is never the only signal: the glyph is always in the markup, and eink shows it.

## E-ink rules

Black on white, 3px borders, no animation or transitions, no shadows, no rounded corners, large type and targets, visible focus. Agent text shows a dashed box and an `[AGENT]` label.

## Markup example

    <section class="section">
      <h3>Health</h3>
      <a class="card" data-type="sprint" href="#t42"><span class="glyph"></span>Blood work analysis</a>
    </section>

## Not covered here

Habit styling is out of scope for Phases 1-3.
