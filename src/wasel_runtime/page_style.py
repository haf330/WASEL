"""The one shared look for every operations page (design refresh, owner 2026-11-22: D1 Route
palette, D4 responsive buttons, D6 Nunito Sans shipped in the app, D7 line icons). See the
workspace skill `experiments/design/wasel-soft-ui`. Text colours meet WCAG AA on the page surface
(checked by tests); motion only when the computer allows it and Calm is off; anything that needs
a person is never given motion.
"""

STYLE = """
@font-face{font-family:"Nunito Sans";font-style:normal;font-weight:300 900;
font-display:swap;src:url("/operations/assets/fonts/nunito-sans-latin-wght.woff2") format("woff2")}
:root{--ink:#1e293b;--muted:#4a5568;--label:#556274;--paper:#e9eef5;--card:#e9eef5;
--line:#d5dce7;--hi:#ffffff;--lo:#c3cbd8;--edge:#7b879b;--primary:#1d4ed8;
  --primary-soft:#dbe4fb;
--link:var(--primary);--accent:#ea580c;--accent-ink:#b4410a;--accent-soft:#fde3d3;
--red:#b91c1c;--red-fill:#b91c1c;--red-soft:#f8dcdc;--amber:#92580a;--green:#166534;
--green-soft:#d7ecdd;--radius:18px;--ease:cubic-bezier(.2,.8,.2,1);
--raised:6px 6px 14px var(--lo),-6px -6px 14px var(--hi);
--raised-sm:3px 3px 7px var(--lo),-3px -3px 7px var(--hi);
--raised-lg:9px 9px 20px var(--lo),-9px -9px 20px var(--hi);
--inset:inset 3px 3px 7px var(--lo),inset -3px -3px 7px var(--hi)}
body{font:15px/1.5 "Nunito Sans",system-ui,sans-serif;margin:0 auto 32px;max-width:1120px;
  padding:0 20px;
color:var(--ink);background:var(--paper)}
a{color:var(--link)}
:focus-visible{outline:2px solid var(--primary);outline-offset:2px}
.topbar{display:flex;flex-wrap:wrap;align-items:center;gap:.5rem 1.2rem;margin:16px 0 22px;
padding:10px 18px;background:var(--paper);border-radius:var(--radius);box-shadow:var(--raised)}
.topbar .brand{font-weight:800;letter-spacing:.14em;font-size:13px;color:var(--ink)}
.topbar nav{display:flex;flex-wrap:wrap;gap:.3rem}
.topbar nav a{color:var(--ink);text-decoration:none;padding:4px 12px;border-radius:999px;
font-size:.92rem}
.topbar nav a:hover{box-shadow:var(--raised-sm)}
.topbar nav a[aria-current]{box-shadow:var(--inset);color:var(--primary);font-weight:700}
.topbar nav a{display:inline-flex;align-items:center;gap:.4rem}
h1{font-size:24px;margin:0 0 4px;font-weight:700}
h2{font-size:12.5px;margin:30px 0 10px;text-transform:uppercase;letter-spacing:.09em;
color:var(--label);font-weight:700}
.target-missed{color:var(--red);font-weight:600}.target-at-risk{color:var(--amber);
  font-weight:600}
.target-met{color:var(--green)}.target-too-few{color:var(--muted);font-style:italic}
.banner{border:2px solid var(--red);background:var(--red-soft);color:#7f1d1d;padding:10px 14px;
margin:14px 0;border-radius:14px;font-weight:600}
.banner.calm{border-color:#c9a227;background:#f6ecc9;color:#5c4705}
form.why input[name=detail]{min-width:16em}.release-actions{margin:10px 0}
p.note{color:var(--muted);margin:0 0 16px}
table{border-collapse:separate;border-spacing:0;width:100%;background:var(--paper);
border-radius:14px;box-shadow:var(--raised);overflow:hidden}
th,td{border:0;border-bottom:1px solid var(--line);padding:8px 10px;text-align:left;
vertical-align:top}
tr:last-child td{border-bottom:0}
th{font-size:11.5px;text-transform:uppercase;letter-spacing:.07em;color:var(--label);
font-weight:700}
caption{font-size:.82rem;color:var(--muted);padding:0 0 6px;text-align:left}
.empty{color:var(--muted);font-style:italic}
.flash{padding:10px 14px;background:var(--paper);box-shadow:var(--inset);margin:12px 0;
border-radius:14px}
form.act{display:inline-block;margin:3px 6px 3px 0}
button{font:inherit;font-weight:600;padding:6px 16px;min-height:36px;cursor:pointer;
border:1px solid var(--edge);border-radius:999px;background:var(--paper);color:var(--primary);
box-shadow:var(--raised-sm);display:inline-flex;align-items:center;gap:.4rem}
button:hover{box-shadow:var(--raised);transform:translateY(-1px)}
button:active,button[aria-pressed='true']{box-shadow:var(--inset);
  transform:translateY(0) scale(.98)}
button.primary{background:var(--primary);color:#fff;border-color:var(--primary)}
button.primary:hover{background:#1e40af}
button[aria-busy='true']{cursor:progress;color:var(--muted);box-shadow:var(--inset)}
button[aria-busy='true']::before{content:"";width:.85em;height:.85em;border-radius:50%;
border:2px solid currentColor;border-right-color:transparent}
.flash::before{content:"✓ ";color:var(--green);font-weight:800}
label.who{display:block;margin:8px 0 0}
input[type=text],input:not([type]),textarea,select{font:inherit;padding:5px 10px;
border:1px solid var(--edge);border-radius:10px;background:var(--paper);box-shadow:var(--inset);
color:var(--ink)}
pre,code{font:13px/1.4 ui-monospace,monospace}pre{white-space:pre-wrap;margin:0}
.chip{display:inline-block;margin:2px 5px 2px 0;padding:0 .6rem;border-radius:999px;
background:var(--paper);box-shadow:var(--raised-sm);font-size:.83rem;line-height:1.7}
.needs-you .chip{background:var(--red-soft);box-shadow:none;color:#7f1d1d}
.icon{width:1.1em;height:1.1em;vertical-align:-.18em;flex:none}
details.explain{display:inline-block;margin-left:.35rem;vertical-align:middle}
details.explain>summary{list-style:none;cursor:pointer;width:1.35rem;height:1.35rem;
  border-radius:50%;
display:inline-grid;place-items:center;font-size:.78rem;font-weight:800;color:var(--label);
  box-shadow:var(--raised-sm);
text-transform:none;letter-spacing:0}
details.explain>summary::-webkit-details-marker{display:none}
details.explain[open]>summary{box-shadow:var(--inset);color:var(--primary)}
details.explain>p{font-size:.88rem;font-weight:400;text-transform:none;letter-spacing:0;
  color:var(--muted);
max-width:46rem;margin:.4rem 0 .6rem}
.visually-hidden{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
.agent{display:inline-flex;align-items:center;gap:.4rem;font-size:.85rem;margin-left:auto}
.agent .beat{width:10px;height:10px;border-radius:50%;background:#aab3c2;
  box-shadow:var(--inset)}
.agent[data-working='true'] .beat{background:var(--accent);
  box-shadow:0 0 0 3px var(--accent-soft)}
.agent .words{color:var(--muted)}
.calm-switch{font-size:.8rem;padding:2px 12px}
.rel{color:var(--muted);font-size:.85em}
.changed{background-color:var(--accent-soft)!important}
.updated-note{margin:.4rem 0;font-size:.9rem}
.closing{background-color:var(--green-soft)!important}
.case-card.closing{position:relative}
.case-card.closing::after{content:"✓ Closed";position:absolute;top:.5rem;right:.6rem;
background:var(--green);color:#fff;border-radius:10px;padding:0 .5rem;font-size:.8rem;
font-weight:700}
tr.closing td:first-child::after{content:" ✓ Closed";color:var(--green);font-weight:700}
.moment{box-shadow:0 0 0 3px var(--green-soft);border-radius:var(--radius)}
.count .reset{display:block;font-size:.75rem;color:var(--muted)}
/* Soft UI (owner, 2026-11-22; experiments/design/wasel-soft-ui). The case-list parts are drawn
   in case_pages.STYLE; "body" lifts these rules over it so every page shares one look. */
body .case-filters{gap:.3rem;padding:4px;border-radius:999px;box-shadow:var(--inset);
width:max-content;max-width:100%;flex-wrap:wrap}
body .case-filters a{border:0;border-radius:999px;color:var(--ink);padding:.35rem .9rem}
body .case-filters a[aria-current]{background:var(--paper);color:var(--primary);
font-weight:600;box-shadow:var(--raised-sm)}
body .case-tools{align-items:center;gap:.6rem 1rem}
body .count{background:var(--paper);border:0;border-radius:var(--radius);
  box-shadow:var(--raised);
padding:.7rem 1rem;min-width:8rem}
body .count .n{font-size:1.9rem;line-height:1.15;letter-spacing:-.01em}
body .count .what{font-size:11px;text-transform:uppercase;letter-spacing:.08em;
color:var(--label);font-weight:700}
body .count.alert{background:var(--red-soft);box-shadow:var(--raised),
  inset 0 0 0 2px var(--red)}
body .count.good .n{color:var(--green)}
body .counts{gap:14px;margin:.6rem 0 1rem}
body .pipeline{gap:12px}
body .pipeline li{background:var(--paper);border-radius:14px;box-shadow:var(--inset);
padding:.55rem .7rem;min-height:3.6rem}
body .pipeline li:last-child{background:var(--paper)}
body .pipeline .lane{font-size:11px;text-transform:uppercase;letter-spacing:.07em;
color:var(--label)}
body .pipeline .dot{width:13px;height:13px;background:#56657f;box-shadow:var(--raised-sm)}
body .pipeline .dot.needs-you{background:var(--red-fill);
box-shadow:0 0 0 2px var(--paper),0 0 0 4px var(--red-fill)}
body .pipeline .closed-count{font-size:1.4rem;color:var(--green)}
body .track{gap:4px;padding:3px 5px;border-radius:999px;box-shadow:var(--inset)}
body .track i{border:0;background:#cfd6e1;width:8px;height:8px}
body .track i.done{background:#9aa4b5}
body .track i.now{background:var(--accent);box-shadow:0 0 0 2px var(--accent-soft)}
body .needs-you .track i.now{background:var(--red-fill);box-shadow:0 0 0 2px var(--red-soft)}
body .case-list{box-shadow:var(--raised)}
body tr.needs-you td:first-child{box-shadow:inset 4px 0 0 var(--red-fill)}
body .case-cards{gap:18px}
body .case-card{background:var(--paper);border:0;border-radius:var(--radius);
box-shadow:var(--raised);padding:.9rem 1.1rem}
body .case-card.needs-you{box-shadow:var(--raised),inset 5px 0 0 var(--red-fill)}
body .case-card .needs-label{background:var(--red-fill);border-radius:999px;padding:0 .6rem}
body .case-card .latest{border-top:1px solid var(--line)}
body .case-card dt{font-size:11px;text-transform:uppercase;letter-spacing:.06em;
color:var(--label);font-weight:700;padding-top:.1rem}
body .feed{background:var(--paper);border:0;border-radius:var(--radius);
  box-shadow:var(--raised);
padding:.3rem 1rem .7rem}
body .feed h2{margin:.7rem 0 .5rem}
body .feed li{border-top:1px solid var(--line);box-shadow:inset 3px 0 0 #b9c1ce}
body .feed li:first-child{border-top:0}
body .feed .kind-closed{box-shadow:inset 3px 0 0 var(--green)}
body .feed .kind-stage,body .feed .kind-report,body .feed .kind-decision{
box-shadow:inset 3px 0 0 var(--accent)}
body .case-detail ol,body .case-detail li{border-color:var(--line)}
body .board:not(:has(.view-cards)){grid-template-columns:minmax(0,1fr)}
body .board:not(:has(.view-cards)) .feed{position:static;margin-top:18px}
body .case-list .chip{overflow-wrap:normal;word-break:normal}
body .closing{background-color:var(--green-soft)!important}
body .changed{background-color:var(--accent-soft)!important}
/* Lively plan L7: motion only when the computer allows it and Calm is off. Nothing that needs
   a person is ever given a motion class. */
@media(prefers-reduced-motion:no-preference){
html:not(.calm) .agent[data-working='true'] .beat{animation:beat 2.4s ease-in-out infinite}
html:not(.calm) .arrived{animation:arrive .6s ease-out both}
html:not(.calm) .advanced .track i.now{animation:pop .7s ease-out}
html:not(.calm) .changed{transition:background-color 1.6s ease}
html:not(.calm) button{transition:box-shadow .18s var(--ease),transform .18s var(--ease),
  background-color .18s}
html:not(.calm) button[aria-busy='true']::before{animation:spin .8s linear infinite}
html:not(.calm) .topbar nav a,
  html:not(.calm) .case-filters a{transition:box-shadow .2s var(--ease),color .2s}
@keyframes spin{to{transform:rotate(360deg)}}
html:not(.calm) .closing{animation:closing .9s ease-in forwards}
html:not(.calm) .bump{animation:pop .7s ease-out}
html:not(.calm) .moment{animation:moment 2.4s ease-out}
@keyframes closing{0%{box-shadow:0 0 0 0 #16653480}40%{box-shadow:0 0 0 6px #16653440}
100%{box-shadow:0 0 0 0 #16653400;opacity:.35;transform:scale(.97)}}
@keyframes moment{0%{box-shadow:0 0 0 0 #16653473}30%{box-shadow:0 0 0 8px #1665342e}
100%{box-shadow:0 0 0 3px #d7ecdd}}
@keyframes beat{0%,100%{transform:scale(1);opacity:.7}50%{transform:scale(1.35);opacity:1}}
@keyframes arrive{from{opacity:0;transform:translateY(-8px)}to{opacity:1;transform:none}}
@keyframes pop{0%{transform:scale(1)}40%{transform:scale(1.6)}100%{transform:scale(1)}}
}
.calm *,.calm *::before,.calm *::after{animation:none!important;transition:none!important}
@media(max-width:700px){body{padding:0 14px}button{min-height:44px}
body .count,body .case-card,body .feed,.topbar,table{box-shadow:var(--raised-sm)}
body .count{min-width:0;padding:.5rem .7rem}body .count .n{font-size:1.4rem}
body .pipeline{gap:8px}}
@media(prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;
transition:none!important;scroll-behavior:auto!important}}
"""
