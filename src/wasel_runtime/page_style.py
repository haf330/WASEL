"""Shared Cream Ivory, Pine Velvet and Coral Rocket theme for operations pages."""

STYLE = """
@font-face{font-family:"Nunito Sans";font-style:normal;font-weight:300 900;
font-display:swap;src:url("/operations/assets/fonts/nunito-sans-latin-wght.woff2") format("woff2")}
:root{--ink:#203c32;--muted:#52635a;--label:#52635a;--paper:#f5efe3;--card:#f5efe3;
--line:#ded9cd;--hi:#fffaf1;--lo:#d5cebd;--edge:#8b8273;--primary:#203c32;
  --primary-soft:#dce6db;
--link:var(--primary);--accent:#ef795f;--accent-ink:#a23627;--accent-soft:#f8ddd1;
--red:#a23627;--red-fill:#a23627;--red-soft:#f8ddd1;--amber:#80501f;--green:#356049;
--green-soft:#dce6db;--radius:18px;--ease:cubic-bezier(.2,.8,.2,1);
--raised:6px 6px 14px var(--lo),-6px -6px 14px var(--hi);
--raised-sm:3px 3px 7px var(--lo),-3px -3px 7px var(--hi);
--raised-lg:9px 9px 20px var(--lo),-9px -9px 20px var(--hi);
--inset:inset 3px 3px 7px var(--lo),inset -3px -3px 7px var(--hi)}
body{font:15px/1.5 "Nunito Sans",system-ui,sans-serif;margin:0 auto 32px;max-width:1120px;
  padding:0 20px;
color:var(--ink);background:var(--paper)}
a{color:var(--link)}
:focus-visible{outline:2px solid var(--primary);outline-offset:2px}
body:has(.admin-sidebar) {
  --sidebar-width:15rem;
  --page-padding:clamp(1.25rem,3vw,3.25rem);
  max-width:96rem;
  box-sizing:border-box;
  margin:0 auto 2rem;
  padding-inline:calc(var(--sidebar-width) + var(--page-padding)) var(--page-padding);
}
.admin-sidebar {
  position:fixed;
  z-index:2;
  inset:0 auto 0 0;
  box-sizing:border-box;
  width:var(--sidebar-width);
  padding:clamp(1rem,2vw,1.65rem);
  overflow:auto;
  background:var(--primary);
  color:var(--paper);
}
.admin-sidebar :focus-visible{outline-color:var(--accent)}
.admin-brand {
  display:flex;
  align-items:center;
  gap:.65rem;
  width:max-content;
  border-radius:8px;
  color:var(--paper);
  text-decoration:none;
  font-size:1.25rem;
  font-weight:900;
  letter-spacing:.12em;
}
.admin-brand .icon{color:var(--accent);width:1.4rem;height:1.4rem}
.admin-links{display:grid;gap:1.25rem;margin-top:2.25rem}
.admin-group p {
  margin:0 0 8px 10px;
  color:#c2cbbd;
  font-size:.72rem;
  font-weight:800;
  letter-spacing:.10em;
  text-transform:uppercase;
}
.admin-pages,.admin-sections{display:grid;gap:3px;list-style:none;margin:0;padding:0}
.admin-sections{margin:.15rem 0 .35rem 1.18rem;padding-inline-start:.55rem;
  border-inline-start:1px solid #f5efe338}
.admin-group a {
  display:flex;
  gap:.65rem;
  align-items:center;
  min-height:39px;
  padding:0 .7rem;
  border-radius:10px;
  color:var(--paper);
  text-decoration:none;
  font-weight:650;
}
.admin-group a:hover{background:#2c493e}
.admin-group a[aria-current]{background:#183128;box-shadow:inset 2px 3px 7px #14291f}
.admin-group a[aria-current] .icon{color:var(--accent)}
.admin-group .admin-sections a{min-height:34px;font-size:.86rem;color:#e3e6da}
.admin-group .admin-sections a[aria-current]{color:var(--paper);font-weight:800;
  box-shadow:inset 3px 0 var(--accent)}
button.admin-menu{display:none}
.topbar {
  display:flex;
  align-items:center;
  justify-content:flex-end;
  gap:.65rem;
  margin:0 0 1.6rem;
  padding:.75rem 0;
  min-height:2.25rem;
  border-bottom:1px solid var(--line);
}
.topbar:empty{display:none}
.topbar{flex-wrap:wrap}
/* What the pages count for this viewer (2026-12-04): its own line under the bar's row. */
.topbar .data-scope{order:9;flex:1 0 100%;text-align:right;font-size:13px;color:var(--muted)}
@media(max-width:880px) {
  body:has(.admin-sidebar){padding-inline:var(--page-padding)}
  .admin-sidebar {
    position:relative;
    inset:auto;
    width:auto;
    margin-inline:calc(-1 * var(--page-padding));
    padding:12px var(--page-padding);
    border-radius:0 0 14px 14px;
    overflow:visible;
  }
  .admin-sidebar-head{display:flex;justify-content:space-between;align-items:center;gap:12px}
  button.admin-menu:not([hidden]) {
    display:inline-flex;
    min-height:44px;
    color:var(--paper);
    background:transparent;
    border-color:#9aa89a;
    box-shadow:none;
  }
  .admin-links{margin-top:1rem;grid-template-columns:repeat(auto-fit,minmax(9rem,1fr))}
  .admin-sidebar[data-collapsible]:has(.admin-menu[aria-expanded="false"]) .admin-links {
    display:none;
  }
  .admin-group a,.admin-group .admin-sections a{min-height:44px}
  .topbar{margin-bottom:1rem}
}
h1{font-size:24px;margin:0 0 4px;font-weight:700}
h2{font-size:12.5px;margin:30px 0 10px;text-transform:uppercase;letter-spacing:.09em;
color:var(--label);font-weight:700}
.target-missed{color:var(--red);font-weight:600}.target-at-risk{color:var(--amber);
  font-weight:600}
.target-met{color:var(--green)}.target-too-few{color:var(--muted);font-style:italic}
.banner{border:2px solid var(--red);background:var(--red-soft);color:#812e23;padding:10px 14px;
margin:14px 0;border-radius:14px;font-weight:600}
.banner.calm{border-color:#aa7543;background:#f1e4cf;color:#644023}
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
  transform:translateY(0) scale(.97)}
button.primary{background:var(--primary);color:#fff;border-color:var(--primary)}
button.primary:hover{background:#305447}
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
.needs-you .chip{background:var(--red-soft);box-shadow:none;color:#812e23}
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
.agent .beat{width:10px;height:10px;border-radius:50%;background:#b4b9a9;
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
/* Scrollbars (owner, 2026-12-02): a thin warm pill with no arrows on a clear track, pale on the
   pine sidebar. Chromium and Safari draw ::-webkit-scrollbar; Firefox uses the standard pair,
   which Chromium would otherwise prefer and draw with arrows. */
::-webkit-scrollbar{width:12px;height:12px}
::-webkit-scrollbar-track,::-webkit-scrollbar-corner{background:transparent}
::-webkit-scrollbar-thumb{background:#cdc4b2;border:3px solid transparent;border-radius:999px;
background-clip:padding-box;min-height:36px}
::-webkit-scrollbar-thumb:hover{background-color:#a99f8d}
::-webkit-scrollbar-thumb:active{background-color:var(--edge)}
.admin-sidebar::-webkit-scrollbar-thumb{background-color:#f5efe338}
.admin-sidebar::-webkit-scrollbar-thumb:hover{background-color:#f5efe366}
@supports not selector(::-webkit-scrollbar){*{scrollbar-width:thin;
scrollbar-color:#cdc4b2 transparent}.admin-sidebar{scrollbar-color:#f5efe34d transparent}}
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
body .track{gap:4px;padding:3px 5px;border-radius:999px;box-shadow:var(--inset)}
body .track i{border:0;background:#d4dacc;width:8px;height:8px}
body .track i.done{background:#92a590}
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
body .feed li{border-top:1px solid var(--line);box-shadow:inset 3px 0 0 #bac6b6}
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
html:not(.calm) .tour-card.in{animation:tour-in .22s cubic-bezier(.23,1,.32,1) both}
@keyframes tour-in{from{opacity:0;transform:translateY(6px) scale(.97)}}
html:not(.calm) .agent[data-working='true'] .beat{animation:beat 2.4s ease-in-out infinite}
html:not(.calm) .arrived{animation:arrive .6s ease-out both}
html:not(.calm) .advanced .track i.now{animation:pop .7s ease-out}
html:not(.calm) .changed{transition:background-color 1.6s ease}
html:not(.calm) button{transition:box-shadow .18s var(--ease),transform .18s var(--ease),
  background-color .18s}
html:not(.calm) button[aria-busy='true']::before{animation:spin .8s linear infinite}
html:not(.calm) .case-filters a{transition:box-shadow .2s var(--ease),color .2s}
@keyframes spin{to{transform:rotate(360deg)}}
html:not(.calm) .closing{animation:closing .9s var(--ease) forwards}
html:not(.calm) .bump{animation:pop .7s ease-out}
html:not(.calm) .moment{animation:moment 2.4s ease-out}
@keyframes closing{0%{box-shadow:0 0 0 0 #35604980}40%{box-shadow:0 0 0 6px #35604940}
100%{box-shadow:0 0 0 0 #35604900;opacity:.35;transform:scale(.97)}}
@keyframes moment{0%{box-shadow:0 0 0 0 #35604973}30%{box-shadow:0 0 0 8px #3560492e}
100%{box-shadow:0 0 0 3px #dce6db}}
@keyframes beat{0%,100%{transform:scale(1);opacity:.7}50%{transform:scale(1.35);opacity:1}}
@keyframes arrive{from{opacity:0;transform:translateY(-8px)}to{opacity:1;transform:none}}
@keyframes pop{0%{transform:scale(1)}40%{transform:scale(1.6)}100%{transform:scale(1)}}
}
.calm *,.calm *::before,.calm *::after{animation:none!important;transition:none!important}
@media(max-width:700px){body{padding:0 14px}button{min-height:44px}
body .count,body .case-card,body .feed,table{box-shadow:var(--raised-sm)}
body .count{min-width:0;padding:.5rem .7rem}body .count .n{font-size:1.4rem}}
/* Page tours (owner, 2026-12-04; static/tour.js), as on the Playground. */
.tour-open{margin:4px 0 10px;font-size:13px;min-height:34px}
.tour[hidden]{display:none}
.tour-block{position:fixed;inset:0;z-index:40}
.tour-hole{position:fixed;z-index:41;border-radius:20px;pointer-events:none;
box-shadow:0 0 0 200vmax rgba(14,26,20,.7),0 0 0 3px var(--accent)}
.tour-hole.none{box-shadow:0 0 0 200vmax rgba(14,26,20,.7)}
.tour-card{position:fixed;z-index:42;box-sizing:border-box;width:min(380px,calc(100vw - 24px));
padding:18px 18px 14px;border-radius:18px;background:var(--paper);color:var(--ink);
box-shadow:0 16px 48px rgba(10,20,15,.45),0 2px 6px rgba(10,20,15,.25)}
.tour-card:focus{outline:none}
.tour-card .tour-count{margin:0 0 6px;font-size:12px;font-weight:800;letter-spacing:.08em;
text-transform:uppercase;color:var(--accent-ink);font-variant-numeric:tabular-nums}
.tour-card h2{margin:0 0 6px;font-size:18px;letter-spacing:-.01em;text-transform:none;
color:var(--ink)}
.tour-card .tour-text{margin:0;color:var(--muted);font-size:14.5px;line-height:1.5;
text-wrap:pretty}
.tour-dots{display:flex;gap:5px;margin:14px 0 12px}
.tour-dots i{width:7px;height:7px;border-radius:99px;background:var(--lo)}
.tour-dots i.on{background:var(--accent);width:18px}
.tour-row{display:flex;gap:8px;align-items:center}
.tour-row .skip{border:0;box-shadow:none;background:none;color:var(--muted);padding:6px 4px;
font-weight:650}
.tour-row .skip:hover{box-shadow:none;transform:none;text-decoration:underline}
.tour-row .gap{flex:1}
.tour-row button[hidden]{display:none}
@media(max-width:700px){.tour-card{left:12px!important;right:12px;bottom:12px;top:auto!important;
width:auto}}
@media(prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;
transition:none!important;scroll-behavior:auto!important}}
"""
