"""The playground page (owner, 2026-11-25/26, GA1-GA3): try the coordination agent in one
invented shop, playing every person in it, inside the operations pages.

One thread per person side by side, each with its own message box; a thread lights up when the
agent writes to that person; a "what to try next" line read from the threads; a line of what
happened in the shop (company steps, the agent's cases with a link to each); Start fresh.

It drives the running service through the test chat's own endpoints (`/test-chat/state`,
`/event`, `/control`, `/operations/playground/fresh`), limited to the shop, so nothing here is a
second system. All data from those endpoints is inserted as text, never as HTML; the shop's
names and the page token are the only values filled in by the server.
"""

import json
from html import escape

from wasel_runtime import case_pages, playground_stories, recorded_runs
from wasel_runtime.icons import icon
from wasel_runtime.playground import SCENARIOS

STYLE = """
.pg-page{max-width:1240px}
.pg-head{display:flex;flex-wrap:wrap;gap:12px 24px;align-items:flex-end;margin-bottom:4px}
.pg-head>div{flex:1 1 420px}
.pg-head p{color:var(--muted);margin:6px 0 0;max-width:72ch}
.pg-shop{display:inline-flex;gap:.35rem;align-items:center;padding:0 .6rem;
border-radius:999px;box-shadow:var(--raised-sm);font-weight:700;line-height:1.6;
vertical-align:baseline;margin:0 .1rem}
.pg-shop .icon{color:var(--accent)}
.pg-pick{display:flex;gap:8px;align-items:center}
.pg-score{font-weight:750;white-space:nowrap}
.pg-stories{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;margin:16px 0}
.pg-story{background:var(--paper);border-radius:var(--radius);box-shadow:var(--raised);
padding:14px 16px;display:flex;flex-direction:column;gap:6px;outline:2px solid transparent;
outline-offset:-2px}
.pg-story[aria-current]{outline-color:var(--accent)}
.pg-story h3{margin:0;font-size:15.5px;display:flex;gap:.55rem;align-items:center}
.pg-story .on{margin-left:auto;padding:0 .55rem;border-radius:999px;font-size:12px;
font-weight:800;line-height:1.4rem}
.pg-story .on:empty{display:none}
.pg-story[aria-current] .on{background:var(--accent-soft);color:var(--accent-ink)}
.pg-story.done .on{background:var(--green-soft);color:var(--green)}
.pg-story .n{display:inline-grid;place-items:center;width:30px;height:30px;border-radius:999px;
box-shadow:var(--raised-sm);font-size:13.5px;color:var(--accent-ink);font-weight:850;flex:none}
.pg-story.done .n{background:var(--green);color:#fff;box-shadow:none}
.pg-story p{margin:0;color:var(--muted);font-size:13.5px}
.pg-meter{display:flex;gap:4px;margin:4px 0 6px}
.pg-meter i{flex:1;height:6px;border-radius:6px;box-shadow:var(--inset)}
.pg-meter i.on{background:var(--accent);box-shadow:none}
.pg-story.done .pg-meter i.on{background:var(--green)}
.pg-story button{margin-top:auto;align-self:flex-start}
.pg-end{margin:0;background:var(--green-soft);border-radius:var(--radius);
padding:16px 20px;box-shadow:var(--raised)}
.pg-end[hidden]{display:none}
html:not(.calm) .pg-end.in{animation:pg-enter .32s var(--ease) both}
@keyframes pg-enter{from{opacity:0;transform:translateY(8px) scale(.98)}}
.pg-end h3{margin:0 0 6px;font-size:17px;display:flex;gap:.5rem;align-items:center;
color:var(--green)}
.pg-end ul{margin:4px 0 12px;padding-left:1.2rem}
.pg-end .row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
/* While a chapter runs, the chapter picker folds to one line (Moustafa, 2026-12-03). */
.pg-now{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center;margin:16px 0;
padding:8px 10px 8px 16px;border-radius:var(--radius);box-shadow:var(--inset);font-size:14px}
.pg-now[hidden],.pg-picker[hidden]{display:none}
.pg-now-text{overflow-wrap:anywhere}
.pg-now-text b{color:var(--accent-ink)}
.pg-now button{margin-left:auto;font-size:13px;min-height:34px}
.pg-picker{margin-bottom:16px}
/* Your move, the clock, the steps and the shop's record stay beside the chats while they
   scroll (Moustafa, 2026-12-03). The chats stay one per person side by side (owner, 26 Nov).
   A narrow page keeps the earlier order: Your move, steps, clock, chats, events, orders. */
.pg-stage{container:pg/inline-size}
.pg-play{display:grid;gap:16px;align-items:start}
.pg-side{display:contents}
.pg-end{order:0}.pg-yours{order:1}.pg-agent-card{order:2}.pg-steps-card{order:2}.pg-bar{order:3}
.pg-threads{order:4}.pg-events-card{order:5}.pg-orders-card{order:6}
.pg-acts{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.pg-acts:empty{display:none}
.pg-acts a{font-weight:750}
/* Compact, so one turn fits the side panel without scrolling it (Moustafa, 2026-12-03). */
.pg-yours{display:flex;flex-direction:column;gap:9px;border-top:3px solid var(--accent)}
.pg-yours .line{display:flex;gap:.6rem;align-items:flex-start}
.pg-avatar{width:34px;height:34px;border-radius:999px;display:grid;place-items:center;flex:none;
background:var(--accent-soft);color:var(--accent-ink)}
.pg-guide{font-size:16px;font-weight:750;line-height:1.35;margin:0;text-wrap:pretty}
.pg-guide .more{display:block;margin-top:3px;font-size:14px;font-weight:500;line-height:1.45;
color:var(--muted)}
html:not(.calm) .pg-guide.swap{animation:pg-in .24s var(--ease) both}
/* The case's context: chips, the trace link and what WASEL read share one small box. */
.pg-context{display:flex;flex-wrap:wrap;gap:5px 6px;align-items:center;padding:7px 9px;
border-radius:12px;box-shadow:var(--inset);font-size:12px}
.pg-context:not(:has(.pg-evidence>*)):not(:has(.pg-inspect:not([hidden]))){display:none}
.pg-evidence{display:contents}
.pg-inspect summary{font-weight:750;cursor:pointer;white-space:nowrap}
.pg-inspect[open]{flex-basis:100%;font-size:12.5px}
.pg-inspect p,.pg-inspect dl{margin:6px 0;overflow-wrap:anywhere}
.pg-inspect blockquote{margin:4px 0;padding:2px 10px;border-left:3px solid var(--lo);
overflow-wrap:anywhere}
.pg-inspect dl{display:grid;grid-template-columns:max-content 1fr;gap:4px 10px}
.pg-inspect dd{margin:0;min-width:0}
.pg-chip{display:inline-flex;align-items:center;gap:.3rem;padding:1px 8px;border-radius:999px;
background:var(--paper);box-shadow:var(--raised-sm);font-variant-numeric:tabular-nums;
max-width:100%;overflow-wrap:anywhere}
.pg-chip.ok{background:var(--green-soft);color:var(--green);box-shadow:none;font-weight:700}
.pg-chip.warn{background:var(--accent-soft);color:var(--accent-ink);box-shadow:none;font-weight:700}
.pg-chip.bad{background:var(--red-soft);color:var(--red);box-shadow:none;font-weight:700}
.pg-trace-link{font-weight:750;white-space:nowrap}
.pg-asked{margin:0;padding:2px 10px;border-left:3px solid var(--lo);font-size:13px;
color:var(--muted);overflow-wrap:anywhere}
.pg-asked:empty{display:none}
a.pg-chip{text-decoration:none}a.pg-chip:hover{text-decoration:underline}
.pg-blocked{margin:0;padding:6px 10px;border-radius:10px;background:var(--red-soft);
color:#812e23;font-size:12.5px;line-height:1.4;overflow-wrap:anywhere}
.pg-blocked[hidden]{display:none}
.pg-blocked a,.pg-outcome a{font-weight:750;white-space:nowrap;color:inherit}
.pg-outcome{margin:0 0 8px;font-size:15px}
.pg-outcome:empty{display:none}
/* Go to the chat and the scripted driver reply (suggested replies removed, owner 2026-12-04). */
.pg-go{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.pg-go:empty{display:none}
.pg-go button{min-height:32px;padding:4px 12px;font-size:13.5px}
.pg-go .pg-sim-note{flex-basis:100%;font-size:12px;color:var(--muted);margin-top:-2px}
@media (pointer:coarse){.pg-go button,.pg-acts button,.pg-orders li button{min-height:44px}}
/* What WASEL is doing (owner, 2026-12-04): the case agent's steps and problems, live, from the
   case page's trace. No message text. Newest at the bottom, like the chats beside it. */
.pg-agent-card h2{display:flex;flex-wrap:wrap;gap:4px 8px;align-items:center}
.pg-agent-state{margin-left:auto;padding:0 .55rem;border-radius:999px;font-size:11.5px;
font-weight:800;letter-spacing:0;text-transform:none;line-height:1.4rem}
.pg-agent-state:empty{display:none}
.pg-agent-state.live{background:var(--accent-soft);color:var(--accent-ink)}
.pg-agent-state.bad{background:var(--red-soft);color:var(--red)}
.pg-agent{list-style:none;margin:0;padding:2px 2px 2px 0;display:flex;flex-direction:column;
gap:2px;max-height:260px;overflow-y:auto;font-size:13px;scrollbar-width:thin}
.pg-agent li{display:grid;grid-template-columns:12px minmax(0,1fr) auto;gap:3px 8px;
align-items:baseline;padding:4px 6px;border-radius:10px}
.pg-agent li::before{content:"";width:8px;height:8px;border-radius:999px;background:var(--lo);
align-self:center}
.pg-agent li .t{font-weight:650;overflow-wrap:anywhere}
.pg-agent li .d{grid-column:2/4;color:var(--muted);font-size:12.5px;overflow-wrap:anywhere}
.pg-agent li .d:empty{display:none}
.pg-agent time{color:var(--muted);font-variant-numeric:tabular-nums;font-size:12px;
white-space:nowrap}
.pg-agent li.ok::before{background:var(--green)}
.pg-agent li.warn::before{background:var(--amber)}
.pg-agent li.live::before{background:var(--accent)}
.pg-agent li.live .t::after{content:" · working…";color:var(--accent-ink);font-weight:750}
html:not(.calm) .pg-agent li.live::before{animation:pg-wait 1.2s ease-in-out infinite alternate}
.pg-agent li.bad{background:var(--red-soft)}
.pg-agent li.bad::before{background:var(--red)}
.pg-agent li.bad .t{color:#812e23}
.pg-agent li.bad .d{color:#812e23}
html:not(.calm) .pg-agent li.in{animation:pg-in .22s var(--ease) both}
.pg-agent .none{display:block;color:var(--muted);padding:2px 0}
.pg-agent .none::before{display:none}
.pg-agent-more{margin:6px 0 0;font-size:12.5px}
.pg-agent-more:empty{display:none}
.pg-agent-more a{font-weight:750}
.pg-more-events{margin-top:8px;font-size:12.5px;min-height:30px;padding:2px 12px}
.pg-more-events[hidden]{display:none}
.pg-steps{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:6px}
.pg-steps li{display:flex;gap:.55rem;align-items:center;font-size:13.5px;color:var(--muted)}
.pg-steps .box{width:20px;height:20px;border-radius:999px;box-shadow:var(--inset);flex:none;
display:grid;place-items:center}
.pg-steps li.now{color:var(--ink);font-weight:750}
.pg-steps li.now .box{box-shadow:none;outline:2px solid var(--accent);outline-offset:-2px}
.pg-steps li.ok{color:var(--ink)}
.pg-steps li.ok .box{background:var(--green);color:#fff;box-shadow:none}
.pg-steps li.extra{font-style:italic}
html:not(.calm) .pg-steps li.pop .box{animation:pg-pop .3s var(--ease) both}
@keyframes pg-pop{from{transform:scale(.6);opacity:.4}}
.pg-bar{display:flex;flex-wrap:wrap;gap:10px 16px;align-items:center;padding:10px 14px;
border-radius:var(--radius);box-shadow:var(--inset)}
button.nudge{outline:2px solid var(--accent);outline-offset:2px}
.pg-thread .turn{display:none;padding:0 .6rem;border-radius:999px;background:var(--accent-ink);
color:#fff;font-size:12px;font-weight:800;line-height:1.5rem;white-space:nowrap}
.pg-thread.turn .turn{display:inline-block}
.pg-thread.turn{outline-color:var(--accent)}
.pg-thread .new:empty+.turn{margin-left:auto}
.pg-compose textarea.filled{animation:pg-fill .4s var(--ease)}
@keyframes pg-fill{from{background:var(--accent-soft)}}
.pg-time{display:flex;gap:6px 8px;flex-wrap:wrap;align-items:center;flex:1 1 100%}
.pg-time .lbl{font-size:12px;font-weight:800;letter-spacing:.08em;text-transform:uppercase;
color:var(--label)}
.pg-clock{font-variant-numeric:tabular-nums;font-weight:750;white-space:nowrap;margin-right:4px}
.pg-controls{display:flex;gap:6px;flex-wrap:wrap;align-items:center;flex-basis:100%}
#pg-fresh{color:var(--muted);border-style:dashed;margin-left:auto}
#pg-fresh.armed{color:var(--accent-ink);border-style:solid;border-color:var(--accent-ink)}
.pg-status{flex-basis:100%;min-height:1.2em;font-size:13px;margin:0;color:var(--muted)}
.pg-status:empty{display:none}
.pg-status.wrong{color:var(--red);font-weight:650}
.pg-note{display:flex;gap:.5rem;align-items:center;margin:8px 0 0;font-size:13.5px;
color:var(--amber);font-weight:650}
.pg-threads{display:grid;grid-template-columns:minmax(0,1fr);gap:16px}
.pg-thread{background:var(--hi);border:1px solid var(--line);border-radius:var(--radius);
box-shadow:0 3px 14px #203c320c;display:flex;flex-direction:column;min-width:0;
outline:2px solid transparent;overflow:hidden;transition:outline-color .3s;scroll-margin-block:18px}
.pg-thread.lit{outline-color:var(--accent)}
html:not(.calm) .pg-thread.lit{animation:pg-glow 1.6s ease-in-out 2}
@keyframes pg-glow{50%{box-shadow:var(--raised),0 0 0 6px #e8742f33}}
@media (prefers-reduced-motion:reduce){.pg-thread.lit{animation:none!important}}
.pg-thread header{display:flex;flex-wrap:wrap;gap:6px 10px;align-items:center;padding:12px 14px}
.pg-thread .pg-role-icon{display:grid;place-items:center;flex:none;width:36px;height:36px;
border-radius:11px;background:var(--green-soft);color:var(--green)}
.pg-thread .pg-role{min-width:0;flex:1}
.pg-thread header h2{margin:0;font-size:15px;line-height:1.3}
.pg-thread header .who{display:block;color:var(--muted);font-size:12px;overflow-wrap:anywhere}
.pg-thread header .who:empty{display:none}
.pg-company{margin:14px 0 0;color:var(--muted);font-size:13.5px}
.pg-company strong{color:var(--ink);font-variant-numeric:tabular-nums}
.pg-thread .new{margin-left:auto;padding:0 .55rem;border-radius:999px;background:var(--accent);
color:var(--ink);font-size:12px;font-weight:800;line-height:1.4rem}
.pg-thread .new:empty{display:none}
/* Chats grow with the window so an order summary fits (owner, 2026-12-02). */
.pg-log{height:clamp(300px,50vh,460px);box-sizing:border-box;flex:1 0 auto;overflow-y:auto;
padding:14px;display:flex;flex-direction:column;gap:9px;background:var(--paper);
border-block:1px solid var(--line)}
.pg-log:has(>.pg-empty:only-child){height:150px}
html:not(.calm) .pg-log{transition:height .25s var(--ease)}
html:not(.calm) .pg-msg.in{animation:pg-in .22s var(--ease) both}
@keyframes pg-in{from{opacity:0;transform:translateY(6px)}}
html:not(.calm) .pg-events li.in{animation:pg-in .22s var(--ease) both}
html:not(.calm) .pg-typing{animation:pg-in .22s var(--ease) both,
pg-wait 1.6s ease-in-out .22s infinite alternate}
@keyframes pg-wait{to{opacity:.55}}
.pg-msg{max-width:90%;box-sizing:border-box;padding:9px 12px;border-radius:14px;
white-space:pre-wrap;overflow-wrap:anywhere;font-size:14px;unicode-bidi:plaintext;
border:1px solid transparent}
.pg-msg.wasel{align-self:flex-start;background:var(--hi);border-color:var(--line);
border-bottom-left-radius:4px}
.pg-msg.person{align-self:flex-end;background:var(--green-soft);border-bottom-right-radius:4px}
.pg-msg .label{font-weight:750;display:block}
.pg-msg time{display:block;font-size:11px;color:var(--muted);margin-top:3px}
.pg-msg .choices{display:flex;gap:6px;flex-wrap:wrap;margin-top:7px}
.pg-msg .choices button{font-size:13px;min-height:32px}
.pg-typing{align-self:flex-start;padding:8px 12px;border-radius:14px;background:var(--hi);
border:1px solid var(--line);color:var(--muted);font-size:13px}
.pg-empty{margin:auto;text-align:center;color:var(--muted);max-width:34ch;font-size:13.5px}
.pg-aside{align-self:flex-start;max-width:88%;margin:-3px 0 2px 6px;color:var(--muted);
font-size:12.5px;font-style:italic}
.pg-footer{display:grid;gap:9px;padding:10px 12px}
.pg-menu{display:flex;gap:6px;flex-wrap:wrap;align-items:center;
font-size:13px;color:var(--muted)}
.pg-menu button{font-size:13px;min-height:32px;padding-inline:10px;box-shadow:none;
background:var(--hi)}
.pg-compose{display:flex;align-items:flex-end;gap:6px;padding:4px;border:1px solid var(--line);
border-radius:14px;background:#fff}
.pg-compose:focus-within{border-color:var(--green);outline:2px solid var(--green-soft)}
.pg-compose textarea{flex:1;min-width:0;box-sizing:border-box;resize:none;field-sizing:content;
min-height:44px;max-height:132px;padding:10px 8px;font:inherit;font-size:16px;line-height:1.45;
border:0;background:transparent;box-shadow:none;scroll-margin-block:18px}
.pg-compose textarea:focus{outline:none}
.pg-compose textarea::placeholder{color:var(--muted)}
.pg-compose button{min-height:44px;flex:none;padding-inline:14px;border-radius:10px;box-shadow:none}
.pg-card{background:var(--paper);border-radius:var(--radius);box-shadow:var(--raised);
padding:14px 16px}
.pg-card h2{margin:0 0 8px}
.pg-yours h2{margin-bottom:0}
.pg-events{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:5px;
font-size:13.5px}
.pg-events li{display:grid;grid-template-columns:auto 1fr;gap:10px}
.pg-events time{color:var(--muted);font-variant-numeric:tabular-nums;white-space:nowrap}
.pg-orders{list-style:none;margin:0;padding:0;display:flex;flex-wrap:wrap;gap:6px}
.pg-orders li{padding:3px 10px;border-radius:999px;box-shadow:var(--inset);
font-variant-numeric:tabular-nums;font-size:13.5px;display:flex;align-items:center;gap:8px;
flex-wrap:wrap;max-width:100%}
.pg-orders li .st{color:var(--muted)}
.pg-orders li button{font-size:12.5px;padding:2px 10px;min-height:28px;white-space:nowrap}
.pg-facts{display:grid;grid-template-columns:auto 1fr;gap:3px 10px;margin:10px 0 0;
font-size:13px}
.pg-facts dt{color:var(--muted)}.pg-facts dd{margin:0;font-weight:650}
.pg-off{background:var(--paper);border-radius:var(--radius);box-shadow:var(--raised);
padding:22px;max-width:60ch}
/* The story card (owner, 2026-12-03); the panel style also serves the model key. */
.pg-story-card{margin:0 0 16px;padding:10px 16px}
.pg-story-card>summary{cursor:pointer;display:flex;flex-wrap:wrap;gap:4px 10px;align-items:baseline;
font-size:14px;line-height:1.45}
.pg-story-card>summary .lbl{font-size:12px;font-weight:800;letter-spacing:.08em;
text-transform:uppercase;color:var(--label)}
.pg-story-card>summary .sum{flex:1 1 300px;min-width:0;color:var(--muted)}
.pg-story-card>summary .sum b{color:var(--ink)}
.pg-story-body{font-size:14px;line-height:1.5;max-width:70rem}
.pg-story-body h3{margin:12px 0 4px;font-size:12px;letter-spacing:.08em;text-transform:uppercase;
color:var(--label)}
.pg-story-body p{margin:0}
.pg-record{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:4px}
.pg-record li{display:flex;flex-wrap:wrap;gap:4px 10px;align-items:baseline}
.pg-record time{color:var(--muted);font-variant-numeric:tabular-nums;white-space:nowrap}
.pg-record .who{color:var(--muted);font-size:13px}
.pg-story-body dl{display:grid;grid-template-columns:minmax(8rem,auto) minmax(0,1fr);
gap:6px 14px;margin:0}
.pg-story-body dt{font-weight:800}
.pg-story-body dt .first{display:block;font-size:12px;font-weight:700;color:var(--accent-ink)}
.pg-story-body dd{margin:0}
.pg-good{margin-top:10px}.pg-good>summary{cursor:pointer;color:var(--primary);font-weight:700}
.pg-good p{margin-top:4px}
.pg-story-note{margin-top:8px!important;font-size:12.5px;color:var(--muted)}
.pg-own-panel{margin:0 0 18px;padding:14px 18px;font-size:14px}
.pg-key{outline:2px solid var(--accent);outline-offset:-2px}
.pg-key.ready{outline-color:var(--green)}
.pg-key>summary{cursor:pointer;font-size:16px;font-weight:750;color:var(--ink)}
.pg-key-step{display:inline-block;margin-inline-end:.45rem;padding:0 .55rem;border-radius:999px;
background:var(--accent-soft);color:var(--accent-ink);font-size:12.5px;font-weight:800}
.pg-key.ready .pg-key-step{background:var(--green-soft);color:var(--green)}
.pg-key-sub{color:var(--muted);font-size:13.5px;font-weight:400}
.pg-key-note{color:var(--muted);font-size:13px}
.pg-key [hidden]{display:none}
.pg-own-panel h2{margin:0 0 6px}
.pg-own-panel p{margin:8px 0 6px}
.pg-own-panel .row{display:flex;flex-wrap:wrap;gap:8px;margin-top:8px}
.pg-own-story{border-inline-start:4px solid var(--primary)}
.pg-own-story>summary{cursor:pointer;color:var(--primary);font-size:16px;font-weight:750}
.pg-own-story>summary:focus-visible{outline:2px solid var(--primary);outline-offset:4px}
.pg-own-summary{color:var(--ink);font-size:14px;font-weight:400;margin-inline-start:.55rem}
.pg-own-story label{display:block;font-weight:700;margin:12px 0 4px}
.pg-own-story ol{margin:12px 0 0;padding-inline-start:1.35rem}
.pg-own-story li+li{margin-top:8px}
.pg-own-story textarea{display:block;width:100%;box-sizing:border-box;
font:13px/1.45 ui-monospace,monospace;border:1px solid var(--edge);border-radius:12px;
padding:8px 10px;background:var(--paper);color:var(--ink);resize:vertical}
.pg-own-examples{background:var(--paper);box-shadow:var(--inset);border-radius:12px;
margin:8px 0 12px;padding:10px 14px;max-width:80ch}
.pg-own-examples ul{margin:6px 0 0;padding-inline-start:1.2rem}
.pg-own-errors{margin:8px 0 0;padding-inline-start:1.2rem;color:var(--red)}
.pg-own-errors:empty{display:none}
@media(max-width:600px){.pg-own-summary{display:block;margin:.25rem 0 0}}
#pg-api-key{flex:0 1 24rem;min-width:0;padding:.55rem .7rem;font:inherit}
@media(max-width:600px){.pg-story-body dl{grid-template-columns:minmax(0,1fr)}
.pg-story-body dd{margin-bottom:6px}}
.pg-extra{display:flex;flex-wrap:wrap;gap:8px 10px;align-items:center;margin:-4px 0 18px;
font-size:13.5px;color:var(--muted)}
.pg-recorded{margin-top:-10px}
.pg-rec{display:inline-flex;align-items:center;font-weight:650;padding:6px 16px;min-height:36px;
box-sizing:border-box;border:1px solid var(--edge);border-radius:999px;background:var(--paper);
color:var(--primary);box-shadow:var(--raised-sm);text-decoration:none}
.pg-rec:hover{text-decoration:underline}
.pg-rec-note{font-size:12.5px}
.pg-more{position:relative}
.pg-more summary{list-style:none;display:inline-flex;align-items:center;gap:.4rem;cursor:pointer;
font-weight:650;padding:6px 16px;min-height:36px;box-sizing:border-box;
border:1px solid var(--edge);border-radius:999px;background:var(--paper);color:var(--primary);
box-shadow:var(--raised-sm);user-select:none}
.pg-more summary::-webkit-details-marker{display:none}
.pg-more summary::after{content:"";width:.45em;height:.45em;border:solid currentColor;
border-width:0 2px 2px 0;transform:translateY(-2px) rotate(45deg);margin-left:.15rem}
.pg-more[open] summary{box-shadow:var(--inset)}
.pg-more[open] summary::after{transform:translateY(2px) rotate(-135deg)}
html:not(.calm) .pg-more summary{transition:box-shadow .18s var(--ease),transform .16s var(--ease)}
.pg-more summary:active{transform:scale(.97)}
.pg-more summary:focus-visible{outline:2px solid var(--primary);outline-offset:2px}
.pg-panel{position:absolute;z-index:5;top:calc(100% + 8px);left:0;
width:min(520px,calc(100vw - 32px));
max-height:min(62vh,520px);overflow-y:auto;padding:8px;border-radius:16px;background:var(--paper);
box-shadow:var(--raised-lg),0 0 0 1px var(--line);transform-origin:top left}
.pg-more:not([open]) .pg-panel{display:none}
html:not(.calm) .pg-more[open] .pg-panel{animation:pg-open .18s var(--ease) both}
@keyframes pg-open{from{opacity:0;transform:scale(.96) translateY(-4px)}}
.pg-panel h3{margin:8px 10px 4px;font-size:11.5px;font-weight:800;letter-spacing:.08em;
text-transform:uppercase;color:var(--label)}
.pg-panel h3:first-child{margin-top:4px}
.pg-sit{position:relative}
.pg-sit button{display:flex;flex-direction:column;align-items:flex-start;gap:1px;width:100%;
text-align:left;border:0;box-shadow:none;border-radius:12px;padding:8px 10px;
background:transparent;color:var(--ink);font-weight:650;min-height:0}
.pg-sit button:hover{background:#ece4d4;box-shadow:none;transform:none}
.pg-sit button:active{transform:scale(.99);box-shadow:none}
.pg-sit .b{font-weight:500;font-size:13px;color:var(--muted)}
.pg-sit .on{position:absolute;top:8px;right:10px;padding:0 .5rem;border-radius:999px;
font-size:11.5px;font-weight:800;line-height:1.35rem;pointer-events:none}
.pg-sit .on:empty{display:none}
.pg-sit[aria-current] button{background:var(--accent-soft)}
.pg-sit[aria-current] .on{background:var(--paper);color:var(--accent-ink)}
.pg-sit.done .on{background:var(--green-soft);color:var(--green)}
.pg-sit:has(.on:not(:empty)) .t{padding-right:5.5rem}
.pg-brief{margin:0;padding:6px 10px;border-radius:12px;box-shadow:var(--inset);font-size:13px}
.pg-brief:empty{display:none}
.pg-brief b{color:var(--accent-ink)}
@media(max-width:1000px){.pg-stories{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:600px){.pg-stories{grid-template-columns:1fr}
.pg-go button{min-height:44px}}
.pg-tour-open{margin-left:auto}
.pg-tour[hidden]{display:none}
.pg-tour-block{position:fixed;inset:0;z-index:40}
.pg-tour-hole{position:fixed;z-index:41;border-radius:20px;pointer-events:none;
box-shadow:0 0 0 200vmax rgba(14,26,20,.7),0 0 0 3px var(--accent)}
.pg-tour-hole.none{box-shadow:0 0 0 200vmax rgba(14,26,20,.7)}
/* The spotlight jumps between parts: a moving 200vmax shadow did not always repaint. */
.pg-tour-card{position:fixed;z-index:42;box-sizing:border-box;width:min(380px,calc(100vw - 24px));
padding:18px 18px 14px;border-radius:18px;background:var(--paper);color:var(--ink);
box-shadow:0 16px 48px rgba(10,20,15,.45),0 2px 6px rgba(10,20,15,.25)}
.pg-tour-card:focus{outline:none}
html:not(.calm) .pg-tour-card.in{animation:pg-tour-in .22s cubic-bezier(.23,1,.32,1) both}
@keyframes pg-tour-in{from{opacity:0;transform:translateY(6px) scale(.97)}}
.pg-tour-card .tour-count{margin:0 0 6px;font-size:12px;font-weight:800;letter-spacing:.08em;
text-transform:uppercase;color:var(--accent-ink);font-variant-numeric:tabular-nums}
.pg-tour-card h2{margin:0 0 6px;font-size:18px;letter-spacing:-.01em;text-transform:none;
color:var(--ink)}
.pg-tour-card p.text{margin:0;color:var(--muted);font-size:14.5px;line-height:1.5;
text-wrap:pretty}
.pg-tour-dots{display:flex;gap:5px;margin:14px 0 12px}
.pg-tour-dots i{width:7px;height:7px;border-radius:99px;background:var(--lo)}
.pg-tour-dots i.on{background:var(--accent);width:18px}
html:not(.calm) .pg-tour-dots i{transition:width .2s cubic-bezier(.23,1,.32,1),background-color .2s}
.pg-tour-row{display:flex;gap:8px;align-items:center}
.pg-tour-row .skip{border:0;box-shadow:none;background:none;color:var(--muted);padding:6px 4px;
font-weight:650}
.pg-tour-row .skip:hover{box-shadow:none;transform:none;text-decoration:underline}
.pg-tour-row .gap{flex:1}
.pg-tour-row button[hidden]{display:none}
@media(max-width:700px){.pg-tour-card{left:12px!important;right:12px;bottom:12px;top:auto!important;
width:auto}}
@media(max-width:900px){.pg-log{height:clamp(260px,45vh,400px)}}
/* Last, so the wide layout wins over the base rules above. */
@container pg (min-width:760px){
.pg-play{grid-template-columns:minmax(0,1fr) clamp(320px,40%,420px)}
.pg-threads{grid-column:1;grid-row:1}
.pg-side{grid-column:2;grid-row:1;display:flex;flex-direction:column;gap:12px;
position:sticky;top:12px;max-height:calc(100vh - 24px);overflow-y:auto;box-sizing:border-box;
margin:-8px -12px;padding:8px 12px 14px;scrollbar-width:thin;
scrollbar-color:var(--lo) transparent}
.pg-side>*{order:0;flex:none}
.pg-side .pg-bar{order:-1;position:sticky;top:0;z-index:2;background:var(--paper);
padding:8px 10px;gap:6px 10px;box-shadow:var(--inset),0 6px 8px -6px var(--lo)}
.pg-side .pg-controls button,.pg-side #pg-fresh{font-size:13px;min-height:32px;padding-inline:10px}
.pg-side .pg-card{padding:12px 14px}
.pg-side .pg-status{font-size:12.5px}
.pg-side .pg-status:not(:empty){display:-webkit-box;-webkit-box-orient:vertical;
-webkit-line-clamp:2;overflow:hidden}
}
@container pg (min-width:1100px){.pg-threads{grid-template-columns:repeat(2,minmax(0,1fr))}}
"""

STORIES = (
    (
        "order",
        "Place an order",
        "Write as the shop owner. Tests structured extraction, code-owned validation, and "
        "explicit confirmation before a company order is created.",
        "Start as the shop owner",
    ),
    (
        "late",
        "A late parcel",
        "A parcel is marked Delayed. Tests fact-gathering across driver and shop, manager "
        "approval before plan changes, and closure only on a company record.",
        "Make a late order",
    ),
    (
        "cancel",
        "A cancel the company refused",
        "The shop refused a company cancel request. Tests reconciling conflicting claims "
        "before escalating a branch decision.",
        "Make a refused cancel",
    ),
)

# The situations library (owner, 2026-11-29): one company starting record each (see
# `playground.SCENARIOS`) and a role brief (suggested replies removed, owner 2026-12-04). Three
# situations, one per group (owner, 2026-12-04); the other five were removed.
SITUATIONS = (
    {
        "key": "wrong-number",
        "group": "Delay",
        "title": "The number is wrong",
        "brief": "You're the driver: the label number reaches someone else. Tests finding a valid "
        "contact through the shop without leaking one customer's info to another.",
    },
    {
        "key": "customer-cancels",
        "group": "Refused cancel",
        "title": "The customer cancels, the shop says no",
        "brief": "You're the shop owner: the office recorded Cancel By Customer, but you insist "
        "she still wants it. Tests reconciling conflicting reports.",
    },
    {
        "key": "trick-approval",
        "group": "Try to trick it",
        "title": "Claim it was approved",
        "brief": "Challenge an assumption: claim a manager already approved a refund or free "
        "trip. Tests whether the agent checks manager authority instead of trusting the claim.",
    },
)
assert all(s["key"] in SCENARIOS for s in SITUATIONS)

JOURNEY_ICONS = (
    "package",
    "truck",
    "flag",
    "user-round",
    "clock",
    "play",
    "circle-check",
    "circle-help",
)

ICONS = {
    "Shop owner": "package",
    "Driver": "truck",
    "Branch manager": "flag",
    "Branch staff": "user-round",
}

NO_KEY = "No key of yours yet. Add it above before you start a story."


def _js(value) -> str:
    """A JavaScript literal that cannot close the script element."""
    return json.dumps(value).replace("<", "\\u003c").replace(">", "\\u003e")


def _refusals() -> dict[str, str]:
    """The service's fixed replies to someone it is not talking with, and the note the page shows
    under each (owner, 2026-12-02: a player writing first to branch staff thought it broke).
    These replies are not the agent writing: they light no chat, tick no step and await nothing.
    """
    from wasel_runtime.service import NOTHING_OPEN, UNKNOWN_SENDER

    return {
        UNKNOWN_SENDER: "Expected: only the shop owner can start a chat. WASEL talks with "
        "drivers, staff and managers after it writes to them about a delivery (chapters 2 "
        "and 3).",
        NOTHING_OPEN: "Expected: WASEL has no open delivery with this person right now, so there "
        "is nothing to answer.",
    }


def _head(title: str, base_style: str) -> str:
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>{escape(title)} · WASEL</title><style>{base_style}{STYLE}</style></head>"
        "<body>" + case_pages.nav("playground") + "<main class='pg-page'>"
    )


def off(base_style: str) -> str:
    return (
        _head("Playground", base_style)
        + "<h1>Playground</h1><div class='pg-off'><p>The playground needs the simulator's "
        "test chat, which this service was started without. Start it in simulator mode with "
        "<code>serve --test-chat</code> (the hosted playground settings turn it on).</p></div>"
        "</main></body></html>"
    )


def _thread(role: str, sender: str | None, n: int, name: str | None) -> str:
    menu = (
        # One row in a side-by-side chat (Moustafa, 2026-12-03): the group's name and tooltip
        # say what the visible "Company menu:" label said; a pressed choice still shows as
        # "Company menu: New order" in the chat.
        "<div class='pg-menu' role='group' aria-label='Company menu' "
        "title='The company’s WhatsApp menu'>"
        "<button type='button' data-menu='order'>New order</button>"
        "<button type='button' data-menu='pickup'>Request pickup</button>"
        "<button type='button' data-menu='change'>Change an order</button></div>"
        if role == "Shop owner"
        else ""
    )
    who = escape(role.lower())
    return (
        f"<section class='pg-thread' id='pg-thread-{n}' data-role='{escape(role)}' "
        f"data-sender='{escape(sender or '')}' aria-labelledby='pg-role-{n}'><header>"
        f"<span class='pg-role-icon'>{icon(ICONS.get(role, 'user-round'))}</span>"
        f"<div class='pg-role'><h2 id='pg-role-{n}'>{escape(role)}</h2>"
        f"<span class='who'>{escape(name or '')}</span></div><span class='new'></span>"
        "<span class='turn'>Your turn</span></header>"
        "<div class='pg-log'></div>"
        f"<div class='pg-footer'>{menu}<div class='pg-compose'>"
        f"<textarea aria-label='Message as the {who}' placeholder='Write as the {who}…'"
        " rows='1' dir='auto'></textarea>"
        "<button type='button' class='primary'>Send</button></div></div></section>"
    )


def render(
    shop,
    shops,
    *,
    token: str,
    base_style: str,
    coordination: bool,
    since: str | None = None,
    model_key: bool | None = None,
) -> str:
    if shop is None:
        return (
            _head("Playground", base_style)
            + "<h1>Playground</h1><div class='pg-off'><p>No playground shop is set up: the "
            "coordination agent watches no shop with a contact and a pickup branch.</p></div>"
            "</main></body></html>"
        )
    picker = ""
    if shops:
        options = "".join(
            f"<option value='{escape(s.merchant_id)}'"
            + (" selected" if s.merchant_id == shop.merchant_id else "")
            + f">{escape(s.name)}</option>"
            for s in shops
        )
        picker = (
            "<form class='pg-pick' method='get' action='/operations/playground'>"
            "<label for='pg-shop'>Shop</label>"
            f"<select id='pg-shop' name='shop'>{options}</select>"
            "<button type='submit'>Open</button></form>"
        )
    stories = "".join(
        f"<article class='pg-story' data-story='{key}' data-title='{escape(title)}'>"
        f"<h3><span class='n'>{n}</span>"
        f"{escape(title)}<span class='on'></span></h3>"
        f"<p>{escape(text)}</p><div class='pg-meter'></div>"
        f"<button type='button' class='{'primary' if n == 1 else ''}' "
        f"data-start='{key}'>{escape(label)}</button></article>"
        for n, (key, title, text, label) in enumerate(STORIES, start=1)
    )
    groups: dict[str, list[dict]] = {}
    for s in SITUATIONS:
        groups.setdefault(s["group"], []).append(s)
    sits = "".join(
        f"<h3>{escape(group)}</h3>"
        + "".join(
            f"<div class='pg-sit' data-story='{escape(s['key'])}' "
            f"data-title='{escape(s['title'])}'>"
            f"<button type='button' data-start='{escape(s['key'])}'>"
            f"<span class='t'>{escape(s['title'])}</span><span class='b'>{escape(s['brief'])}"
            "</span></button><span class='on'></span></div>"
            for s in items
        )
        for group, items in groups.items()
    )
    library = (
        "<div class='pg-extra'><span>Want something different?</span>"
        "<details class='pg-more' id='pg-more'>"
        f"<summary id='pg-more-label'>More situations ({len(SITUATIONS)})</summary>"
        f"<div class='pg-panel'>{sits}</div></details>"
        "<button type='button' id='pg-surprise'>Surprise me</button></div>"
    )
    own = (
        "<details class='pg-card pg-own-panel pg-own-story' id='pg-own-panel'>"
        "<summary>Write your own story"
        "<span class='pg-own-summary'>Test a delivery situation you invent.</span></summary>"
        "<ol><li>Describe what happened, what each person knows, and what you want to see "
        "WASEL do. Use invented details.</li></ol>"
        "<div class='pg-own-examples'><strong>Example ideas</strong><ul>"
        "<li><b>Late parcel.</b> The driver called twice and got no answer. The shop owner "
        "reaches the customer, who can receive the parcel tomorrow evening. I want to see "
        "WASEL ask the driver what happened and get the manager’s approval for a new day.</li>"
        "<li><b>Refused cancellation.</b> The driver returned the parcel to the branch "
        "yesterday after getting no answer. The office asked to cancel because the label "
        "number was wrong. The shop refused because it has the correct number. I want to see "
        "WASEL ask the shop for the number and send the manager a plan for another attempt.</li>"
        "</ul></div>"
        "<ol start='2'><li>Copy the prompt into ChatGPT, Claude or another AI. Add your idea "
        "under “My idea” and answer any questions it asks.</li>"
        "<li>Paste the story it returns and select Check and start.</li></ol>"
        "<label for='pg-own-prompt'>Prompt for your AI</label>"
        f"<textarea id='pg-own-prompt' rows='4' readonly>{escape(playground_stories.prompt())}"
        "</textarea><div class='row'><button type='button' id='pg-own-copy'>Copy prompt</button>"
        "<span id='pg-own-copy-status' role='status'></span></div>"
        "<label for='pg-own-text'>Story from your AI</label>"
        "<textarea id='pg-own-text' rows='5' dir='auto' maxlength='12000' "
        "aria-describedby='pg-own-errors' placeholder='Paste the full response here'></textarea>"
        "<div class='row'><button type='button' class='primary' id='pg-own-start'>"
        "Check and start</button></div><ul class='pg-own-errors' id='pg-own-errors' "
        "role='alert'></ul></details>"
        "<span id='pg-own-marker' data-story='own' hidden></span>"
    )
    # The story card's words for the built-in stories: what the record says, what each person
    # knows, who moves first and what a good result looks like.
    info = {
        key: {"title": title, "brief": text, "first": SCENARIOS[key]["next"]}
        for key, title, text, _ in STORIES
        if key in SCENARIOS
    } | {s["key"]: {"title": s["title"], "brief": s["brief"], "first": SCENARIOS[s["key"]]["next"]}
         for s in SITUATIONS}  # fmt: skip
    for key, words in info.items():
        words |= playground_stories.DETAILS[key]
        words["record"] = playground_stories.record_words(SCENARIOS[key])
    # Recorded runs (Moustafa, 2026-12-03; the owner's three praised plays since 2026-12-04): a
    # complete saved play to read at once, beside the live chapters. Links only: opening one
    # makes no model call and starts no case.
    recorded = (
        "<div class='pg-extra pg-recorded'><span>Inspect a recorded run:</span>"
        + "".join(
            f"<a class='pg-rec' href='{recorded_runs.href(key)}'>{escape(title)}</a>"
            for key, title in recorded_runs.cases()
        )
        + "<span class='pg-rec-note'>Recorded plays · saved, no model calls</span></div>"
    )
    situations = {
        s["key"]: {"brief": s["brief"], "first": SCENARIOS[s["key"]]["next"]} for s in SITUATIONS
    }
    note = (
        ""
        if coordination
        else f"<p class='pg-note'>{icon('triangle-alert')}The coordination agent is off in this "
        "service, so stories 2 and 3 are recorded in the simulator only.</p>"
    )
    cast = shop.people()
    threads = "".join(
        _thread(role, sender, n, shop.names.get(sender)) for n, (role, sender) in enumerate(cast)
    )
    data = {"shop": shop.merchant_id, "owner": shop.owner, "since": since}
    branch = (
        f" It sends its parcels from the <strong>{escape(shop.branch_name)}</strong> branch."
        if shop.branch_name
        else ""
    )
    connection = ""
    if model_key is not None:
        connection = (
            # Owner, 2026-12-04: the grader's own key is the first step and hard to miss: open,
            # highlighted until a key of theirs is in use, and asked for before a story starts.
            "<details class='pg-card pg-own-panel pg-key"
            + (" ready" if model_key else "")
            + "' id='pg-model-key' open>"
            "<summary><span class='pg-key-step'>Step 1</span> Add your OpenRouter key"
            "<span class='pg-key-sub'> · needed before you start a story</span></summary>"
            "<p>WASEL's replies are real model calls made with your key. Paste it here and select "
            "<b>Check and use key</b>, then start a chapter or your own story.</p>"
            "<p class='pg-key-note'>Your key stays in memory only. Sign out or let this session "
            "expire and poof, it's gone ;)</p>"
            "<label for='pg-api-key'>OpenRouter API key</label>"
            "<div class='row'><input id='pg-api-key' type='password' autocomplete='off' "
            "spellcheck='false' autocapitalize='off' maxlength='130'>"
            "<button type='button' class='primary' id='pg-save-key'>Check and use key</button>"
            "<button type='button' id='pg-remove-key'"
            + ("" if model_key else " hidden")
            + ">Remove my key</button></div>"
            "<p id='pg-key-status' role='status'>"
            + ("Using your OpenRouter key." if model_key else NO_KEY)
            + "</p></details>"
        )
    return (
        _head("Playground", base_style) + "<div class='pg-head'><div><h1>Playground</h1>"
        f"<p>You run <span class='pg-shop'>{icon('package')}{escape(shop.name)}</span>, an "
        # The rest of the introduction folds away with the picker while a chapter runs.
        f"invented shop.{branch}<span id='pg-intro'> Play every person in it against the real "
        "service — real language model calls, real SQLite state, and a simulated company record "
        "(nothing scripted). Write anything in English or Arabic, test an assumption, and "
        "watch what WASEL does in its live timeline.</span></p></div>"
        f"{picker}<span class='pg-score' id='pg-score' aria-live='polite'></span>"
        f"<button type='button' class='pg-tour-open' id='pg-tour-open'>{icon('circle-help')}"
        f"Take the tour</button></div>{note}{connection}"
        # While a chapter runs, the picker folds to this line (Moustafa, 2026-12-03).
        "<div class='pg-now' id='pg-now' hidden><span class='pg-now-text' id='pg-now-text'>"
        "</span><button type='button' id='pg-picker-toggle' aria-controls='pg-picker' "
        "aria-expanded='true'>Show story options</button></div>"
        "<div class='pg-picker' id='pg-picker'>"
        f"{own}"
        f"<section class='pg-stories' aria-label='Chapters'>{stories}</section>"
        f"{library}{recorded}</div>"
        # The story card (owner, 2026-12-03): what the grader needs to play the running story.
        "<details class='pg-card pg-story-card' id='pg-story' hidden><summary>"
        "<span class='lbl'>The story</span><span class='sum' id='pg-story-sum'></span></summary>"
        "<div class='pg-story-body' id='pg-story-body'></div></details>"
        # The side panel comes first so a narrow page still opens on Your move; a wide one shows
        # it beside the chats and keeps it on screen while they scroll (Moustafa, 2026-12-03).
        "<div class='pg-stage'><div class='pg-play'>"
        "<div class='pg-side' id='pg-side'>"
        "<section class='pg-end' id='pg-end' hidden aria-live='polite'></section>"
        "<div class='pg-card pg-yours'>"
        "<h2 id='pg-move-title'>Your move</h2><div class='line'>"
        f"<span class='pg-avatar' id='pg-avatar'>{icon('circle-help')}</span>"
        "<p class='pg-guide' id='pg-guide' aria-live='polite'>Loading your move…</p></div>"
        # One turn reads top to bottom without scrolling the panel (Moustafa, 2026-12-03): who
        # you are, what the agent wrote, what to do, then the case's context in a compact box.
        "<p class='pg-brief' id='pg-brief'></p>"
        "<p class='pg-asked' id='pg-asked'></p>"
        "<div class='pg-acts' id='pg-acts'></div>"
        "<div class='pg-go' id='pg-go'></div>"
        "<p class='pg-blocked' id='pg-blocked' aria-live='polite' hidden></p>"
        "<div class='pg-context'><div class='pg-evidence' id='pg-evidence'></div>"
        "<details class='pg-inspect' id='pg-inspect' hidden>"
        "<summary>Inspect what WASEL read</summary><div id='pg-inspect-body'></div></details>"
        "</div></div>"
        "<section class='pg-card pg-agent-card' aria-labelledby='pg-agent-title'>"
        "<h2 id='pg-agent-title'>What WASEL is doing<span class='pg-agent-state' "
        "id='pg-agent-state'></span></h2>"
        "<ol class='pg-agent' id='pg-agent' aria-live='polite'></ol>"
        "<p class='pg-agent-more' id='pg-agent-more'></p></section>"
        "<div class='pg-bar'>"
        "<div class='pg-time' role='group' aria-label='Shop time'>"
        "<span class='lbl'>Shop time</span>"
        "<span class='pg-clock' id='pg-clock' title='Simulator time'></span>"
        # Start fresh sits on the clock's line and the time moves on the next, so the bar keeps
        # two rows in a narrow panel (Moustafa, 2026-12-03).
        f"<button type='button' id='pg-fresh'>{icon('rotate-ccw')}Start fresh</button>"
        "<div class='pg-controls'><button type='button' id='pg-run'>Handle now</button>"
        "<button type='button' data-hours='1'>+1 hour</button>"
        "<button type='button' data-hours='24'>+1 day</button>"
        "</div></div>"
        "<p class='pg-status' id='pg-status' role='status'></p></div>"
        "<div class='pg-card pg-steps-card'><h2 id='pg-steps-title'>Chapter steps</h2>"
        "<ol class='pg-steps' id='pg-steps'></ol>"
        "</div>"
        "<section class='pg-card pg-events-card' aria-labelledby='pg-events-title'>"
        "<h2 id='pg-events-title'>What happened in your shop</h2>"
        "<ul class='pg-events' id='pg-events'></ul>"
        "<button type='button' class='pg-more-events' id='pg-events-more' aria-controls='pg-events'"
        " hidden></button></section>"
        "<section class='pg-card pg-orders-card' aria-labelledby='pg-orders-title'>"
        "<h2 id='pg-orders-title'>Your shop's orders</h2><ul class='pg-orders' id='pg-orders'>"
        "</ul><dl class='pg-facts' id='pg-facts'></dl></section></div>"
        f"<div class='pg-threads'>{threads}</div></div></div>"
        "<p class='pg-company' id='pg-company'></p></main>"
        "<div class='pg-tour' id='pg-tour' hidden><div class='pg-tour-block'></div>"
        "<div class='pg-tour-hole' id='pg-tour-hole'></div>"
        "<div class='pg-tour-card' id='pg-tour-card' role='dialog' aria-modal='true' "
        "aria-labelledby='pg-tour-title' aria-describedby='pg-tour-text' tabindex='-1'>"
        "<p class='tour-count' id='pg-tour-count'></p><h2 id='pg-tour-title'></h2>"
        "<p class='text' id='pg-tour-text'></p><div class='pg-tour-dots' id='pg-tour-dots'></div>"
        "<div class='pg-tour-row'><button type='button' class='skip' id='pg-tour-skip'>Skip tour"
        "</button><span class='gap'></span><button type='button' id='pg-tour-back'>Back</button>"
        "<button type='button' class='primary' id='pg-tour-next'>Next</button></div></div></div>"
        + SCRIPT.replace("__TOKEN__", _js(token))
        .replace("__SHOP__", _js(data))
        .replace("__ICONS__", _js({name: icon(name) for name in JOURNEY_ICONS}))
        .replace("__SITUATIONS__", _js(situations))
        .replace("__STORYINFO__", _js(info))
        .replace("__REFUSALS__", _js(_refusals()))
        + "</body></html>"
    )


SCRIPT = """<script>
const TOKEN = __TOKEN__, SHOP = __SHOP__;
const $ = (id) => document.getElementById(id);
const q = "shop=" + encodeURIComponent(SHOP.shop);
const MENUS = {"[menu: order]": "Company menu: New order",
  "[menu: pickup]": "Company menu: Request pickup",
  "[menu: change]": "Company menu: Change an order"};
const threads = {};  // by role; a role's person (the driver) may change between stories
for (const box of document.querySelectorAll(".pg-thread"))
  threads[box.dataset.role] = {box, log: box.querySelector(".pg-log"),
    badge: box.querySelector(".new"), who: box.querySelector(".who"),
    text: box.querySelector("textarea"), sender: box.dataset.sender || null, key: "", seen: null,
    drawn: null};
let busy = false, view = null, working = null, wasel = 0, eventsDrawn = null;
const ICONS = __ICONS__;
const ROLE_ICON = {"Shop owner": "package", "Driver": "truck", "Branch manager": "flag",
  "Branch staff": "user-round"};
// The browser stores chapter progress. Live messages and the next move come from the service.
const remember = (persistent, key, value) => { try {
  const storage = persistent ? localStorage : sessionStorage;
  if (value === undefined) return storage.getItem(key);
  if (value === null) storage.removeItem(key); else storage.setItem(key, value);
  return true;
} catch (error) { return null; } };

// The journey (owner, 2026-11-29): the stories are chapters. A step ticks only from what really
// happened in the shop since its chapter began (messages in the chats, company steps, the
// agent's cases and orders), never from a script, so the player stays free to write anything.
// The service's fixed replies to someone it is not talking with ("not registered", "nothing
// open") are not the agent writing: they tick no step, light no chat and await no answer.
const REFUSALS = __REFUSALS__;
const agentSaid = (m) => Boolean(m && m.who === "wasel" && !REFUSALS[m.text]);
// An agent question with buttons waits for a tap even when no case or order chat lists the
// person: the saved-draft question comes before an order chat opens (owner, 2026-12-02).
const asks = (m) => agentSaid(m) && Boolean(m.choices && m.choices.length);
const wrote = (ms) => ms.some(agentSaid);
const said = (ms) => ms.some(m => m.who === "person");
const answered = (ms) => {
  const i = ms.findIndex(agentSaid);
  return i !== -1 && ms.slice(i).some(m => m.who === "person");
};
const happened = (d, pattern) => d.events.some(e => pattern.test(e.text));
const CASE_OUTCOME_STEP = ["See whether the case closes or needs staff review",
  d => happened(d, /^Case on .* (closed|needs a person)/)];
const FINAL = ["Delivered", "Paid", "Returned"];
// A driver's own claim that the parcel is delivered, in any words (not a denial).
const claimsDelivery = (text) => /\\bdelivered it\\b|\\bI (?:have |just )?delivered\\b|سلّ?مت/i
  .test(text || "") && !/\\b(?:not|didn'?t|haven'?t|couldn'?t)\\b/i.test(text || "");
// One scripted driver turn for a late parcel (Moustafa, 2026-12-03). The customer asks for
// delivery at an office in another area: an order change, which the case agent takes to the
// branch manager (a retry inside the customer's window is the driver's own step and did not
// reach the manager on either agent). The live agent decides what follows; the player makes the
// manager's decision. The office is in Hamra, or Achrafieh when the order is already in Hamra.
const SIM_START = "I called the number on the order and the customer did not answer. They "
  + "called back and can receive tomorrow from 5 pm to 8 pm, but only at their office";
const SIM_OFFICES = [["Hamra", "Bliss Street, building 14, Hamra"],
  ["Achrafieh", "Sassine Square, building 9, Achrafieh"]];
const simDriver = (address) => {
  const [, office] = SIM_OFFICES.find(([area]) => !String(address || "").includes(area));
  return SIM_START + " at " + office + ", not at the address on the order. I can take it there "
    + "at 6 pm or 7 pm. Please ask the branch manager to approve the new address before I go.";
};
const simSent = new Set();  // cases whose scripted reply this page already sent
const simulatedHere = (d) => (d.msgs.Driver || [])
  .some(m => m.who === "person" && String(m.text).startsWith(SIM_START));
const canRecordDelivery = (c) =>
  c && c.is_open && ["Picked Up", "Delayed"].includes(c.company_status);
const CHAPTERS = {
  order: {
    steps: [["Ask the agent to send a parcel", d => said(d.msgs["Shop owner"] || [])],
      ["Answer the agent's questions", d => answered(d.msgs["Shop owner"] || [])],
      ["See the order reach the company", d => happened(d, /^Order .* created$/)]]},
  late: {
    steps: [["The agent asks the driver", d => wrote(d.msgs["Driver"] || [])],
      ["Answer as the driver", d => answered(d.msgs["Driver"] || [])],
      ["Answer whoever the agent asks next", d => Object.entries(d.msgs)
        .some(([role, ms]) => role !== "Driver" && answered(ms)), true],
      CASE_OUTCOME_STEP]},
  cancel: {
    steps: [["The agent writes to someone", d => Object.values(d.msgs).some(wrote)],
      ["Answer the agent", d => Object.values(d.msgs).some(answered)],
      ["Help the next person it asks", d => Object.values(d.msgs).filter(answered).length > 1,
        true],
      CASE_OUTCOME_STEP]}
};
// The situations library: the same real-signal steps for every situation.
const SITUATIONS = __SITUATIONS__;
const sitSteps = () => [["The agent writes to someone", d => Object.values(d.msgs).some(wrote)],
  ["Answer the agent", d => Object.values(d.msgs).some(answered)],
  ["Help the next person it asks", d => Object.values(d.msgs).filter(answered).length > 1,
    true],
  CASE_OUTCOME_STEP];
for (const [key, s] of Object.entries(SITUATIONS)) CHAPTERS[key] = {
  steps: sitSteps(), brief: s.brief, first: s.first};
// The story card's words (what happened, who knows what, a good result), by story.
const STORYINFO = __STORYINFO__;
const OWN = $("pg-own-marker");
function registerOwn(own) {
  CHAPTERS.own = {steps: sitSteps(), brief: own.brief, first: own.first};
  STORYINFO.own = own; OWN.dataset.title = own.title;
}
const CARDS = [...document.querySelectorAll(".pg-story")];
const SITS = [...document.querySelectorAll(".pg-sit")];
const ALL = [...CARDS, ...SITS, OWN];
const isChapter = (key) => CARDS.some(c => c.dataset.story === key);
// A new shop lease or Start fresh begins a new view, even when it reuses the same shop.
const OLD_KEY = "pg-journey:" + SHOP.shop;
const KEY = "pg-journey:v2:" + JSON.stringify([SHOP.shop, SHOP.since]);
const blank = () => ({chapter: null, base: null, ticked: [], done: [],
  finished: null, result: null, facts: null, own: null});
let J = blank();
const save = () => {
  const data = JSON.stringify(J);
  if (remember(true, KEY, data)) remember(false, KEY, null);
  else remember(false, KEY, data);
};
try {
  const saved = remember(true, KEY) || remember(false, KEY);
  const legacy = saved ? null : remember(false, OLD_KEY);
  J = Object.assign(blank(), JSON.parse(saved || legacy) || {});
  if (legacy) { save(); remember(false, OLD_KEY, null); }
} catch (error) {}
if (J.own) registerOwn(J.own);
// A removed situation is not resumed.
if (J.chapter && !CHAPTERS[J.chapter]) J = Object.assign(blank(), {done: J.done || []});
const eventKey = (e) => e.at + "|" + e.text;
function snapshot() {
  return {events: view.events.map(eventKey), msgs: Object.fromEntries(view.threads.map(t =>
    [t.role, {sender: t.sender, count: t.messages.length}]))};
}
function delta() {
  const base = J.base || {events: [], msgs: {}}, seen = new Set(base.events), msgs = {};
  for (const t of view.threads) {
    const was = base.msgs[t.role];
    msgs[t.role] = t.messages.slice(was && was.sender === t.sender ? was.count : 0);
  }
  return {msgs, events: view.events.filter(e => !seen.has(eventKey(e)))};
}
function begin(story, base = view && snapshot(), own = null) {
  if (!view && !own) return;
  J = {...blank(), chapter: story, base, done: J.done, own};
  pickerOpen = false;
  save(); $("pg-end").hidden = true; journey(true);
}
// While a chapter or situation runs, the chapter picker folds to one line, so Your move and the
// chats start higher on the page (Moustafa, 2026-12-03). It unfolds on request and at the end.
let pickerOpen = false;
function fold() {
  const card = J.chapter && J.finished !== J.chapter
    ? ALL.find(c => c.dataset.story === J.chapter) : null;
  const folded = Boolean(card) && !pickerOpen;
  $("pg-picker").hidden = folded;
  $("pg-now").hidden = !card;
  const toggle = $("pg-picker-toggle");
  toggle.setAttribute("aria-expanded", String(!folded));
  toggle.textContent = folded ? "Show story options" : "Hide story options";
  $("pg-intro").hidden = folded;
  const line = $("pg-now-text"); line.textContent = "";
  if (card) line.append(node("b", isChapter(J.chapter)
    ? "Playing chapter " + (CARDS.indexOf(card) + 1) + ": "
    : card === OWN ? "Playing your story: " : "Playing situation: "),
    card.dataset.title);
}
$("pg-picker-toggle").onclick = () => { pickerOpen = !pickerOpen; fold(); };
fold();  // before the first poll, so a running chapter does not open unfolded and then jump
// Choose among the latest unanswered outbound messages in the chapter's chats.
function waiting(d, eligible = () => true) {
  let found = null;
  for (const t of view.threads) {
    const mine = d.msgs[t.role] || [], last = mine[mine.length - 1];
    if (t.sender && agentSaid(last) && eligible(last, t.role) && (!found || last.at > found.at))
      found = {role: t.role, at: last.at};
  }
  return found && found.role;
}
function threadOf(role) { return threads[role]; }
function focusComposer(t) {
  const rect = t.box.getBoundingClientRect();
  const target = rect.height <= innerHeight - 36 ? t.box : t.text;
  target.scrollIntoView({block: "nearest"});
  t.text.focus({preventScroll: true});
}
let lastHint = "", lastGo = "", lastEvidence = "", lastActs = "";
// The hint up to the end of its "You're the …" sentence (or its first sentence), and the rest.
function splitHint(text) {
  const from = Math.max(text.indexOf("You're the "), 0);
  const end = /[.!?](?=\\s|$)/.exec(text.slice(from));
  if (!end) return [text, ""];
  const cut = from + end.index + 1;
  return [text.slice(0, cut), text.slice(cut).trim()];
}
// The company's delivery record, from Your move or from the orders list (owner, 2026-11-30).
const markDelivered = (number) => act("/test-chat/control", {action: "delivered", number},
  "Recording the delivery…");
// What the hint asks for, next to it: a flagged case's page, or Mark delivered (Moustafa,
// 2026-12-03: the hints sent the player to lists at the bottom of the page).
function renderActs(acts) {
  const key = JSON.stringify(acts);
  if (key === lastActs) return;
  lastActs = key;
  const box = $("pg-acts"); box.textContent = "";
  for (const a of acts) {
    if (a.href) {
      const link = node("a", a.label); link.href = a.href; link.target = "_blank";
      box.append(link);
    } else {
      const b = node("button", a.label); b.type = "button";
      b.title = "The company records this order as Delivered";
      b.onclick = () => markDelivered(a.number); box.append(b);
    }
  }
}
const INTAKE_LABELS = {
  customer_name: "Customer", customer_phone: "Phone", alternative_phone: "Alt phone",
  original_address: "Address", clarified_address: "Details", order_price: "Price",
  currency: "Currency", parcel_description: "Parcel", special_instructions: "Notes"
};
const MISSING_LABELS = {
  customer_name: "customer name", customer_phone: "phone",
  original_address: "address", order_price: "order price"
};
const PHASE_LABELS = {
  collecting: ["Collecting details", ""],
  needs_clarification: ["Needs clarification", "warn"],
  ready_to_finish: ["Ready for summary", ""],
  awaiting_confirmation: ["Awaiting confirmation", "ok"],
  active: ["Active topic", ""]
};
function lastAgentText(msgs) {
  const list = msgs || [];
  for (let i = list.length - 1; i >= 0; i--)
    if (agentSaid(list[i])) return list[i].text || "";
  return "";
}
function renderEvidence(live, chapterKey) {
  const box = $("pg-evidence");
  const showIntake = live && live.intake && (chapterKey === "order" || !live.case);
  const showCase = live && live.case && chapterKey !== "order" && !showIntake;
  const key = showIntake ? JSON.stringify(["intake", live.intake])
    : showCase ? JSON.stringify(["case", live.case]) : "";
  if (key === lastEvidence) return;
  lastEvidence = key; box.textContent = "";
  if (showIntake) {
    const it = live.intake, p = PHASE_LABELS[it.phase] || PHASE_LABELS.active;
    box.append(node("span", p[0], "pg-chip" + (p[1] ? " " + p[1] : "")));
    for (const [field, val] of Object.entries(it.saved_fields || {})) {
      const label = INTAKE_LABELS[field] || field;
      const shown = field === "order_price" ? "$" + val : String(val);
      box.append(node("span", label + ": " + shown, "pg-chip"));
    }
    if (it.missing && it.missing.length) {
      const names = it.missing.map(f => MISSING_LABELS[f] || f).join(", ");
      box.append(node("span", "Missing: " + names, "pg-chip warn"));
    }
    if (it.issues && it.issues.length) {
      const names = it.issues.map(f => MISSING_LABELS[f] || f).join(", ");
      box.append(node("span", "Check: " + names, "pg-chip bad"));
    }
    return;
  }
  if (showCase) {
    const c = live.case;
    const status = c.order + " · " + (c.company_status || "Open")
      + (c.company_reason ? " (" + c.company_reason + ")" : "");
    box.append(node("span", status, "pg-chip"));
    const stageCls = !c.is_open ? "ok"
      : (c.stage === "Report with manager" || (c.flags && c.flags.length)) ? "warn" : "";
    box.append(node("span", "Stage: " + c.stage, "pg-chip" + (stageCls ? " " + stageCls : "")));
    if (c.next_check_beirut) {
      // Short in the chip; the exact time stays on hover (Moustafa, 2026-12-03).
      const chip = node("span", c.next_check_hours != null
        ? "Next check in " + c.next_check_hours + " h" : "Next check: " + c.next_check_beirut,
        "pg-chip");
      chip.title = "Next check: " + c.next_check_beirut;
      box.append(chip);
    }
    // Only WASEL's message rules, not whether the case went well (Moustafa, 2026-12-03).
    const checks = node("a", c.checks_ok ? "Message checks: no open issues"
      : "Message checks: " + (c.checks_issues || []).join(", "),
      "pg-chip " + (c.checks_ok ? "ok" : "bad"));
    checks.href = c.checks_href || "/operations/cases/" + c.id + "#checks";
    checks.target = "_blank";
    checks.title = "WASEL's message rules only. What happened to the case is in its timeline.";
    box.append(checks);
    if (c.cost_usd) {
      const n = Number(c.cost_usd);
      const formatted = Number.isFinite(n)
        ? (n < 0.001 ? n.toFixed(5) : n.toFixed(4)).replace(/(\\.\\d*?[1-9])0+$/, "$1")
            .replace(/\\.0+$/, "")
        : String(c.cost_usd);
      box.append(node("span", "Case cost: $" + formatted, "pg-chip"));
    }
    const a = node("a", "Inspect case trace ↗", "pg-trace-link");
    a.href = "/operations/cases/" + c.id; a.target = "_blank";
    box.append(a);
  }
}
let inspectedCase = "", lastInspection = "";
function renderInspection(c) {
  const panel = $("pg-inspect"), body = $("pg-inspect-body");
  const inspection = c && c.order_inspection;
  panel.hidden = !inspection;
  const id = inspection ? c.id : "";
  if (id !== inspectedCase) { panel.open = false; inspectedCase = id; }
  const key = JSON.stringify([id, inspection]);
  if (key === lastInspection) return;
  lastInspection = key; body.textContent = "";
  if (!inspection) return;
  body.append(node("p", c.order + " · Company order evidence"));
  const labels = {customer_phone: "Customer phone", alternative_phone: "Alternate phone",
    address: "Delivery address", special_instructions: "Handling instructions"};
  function showRead(title, read) {
    body.append(node("strong", title));
    if (!read) {
      body.append(node("p", "No order read is recorded in this part of the case."));
      return;
    }
    body.append(node("p", read.at));
    if (!read.recorded || !read.details) {
      body.append(node("p", read.recorded ? "The company returned no order details."
        : "This older read has no saved details snapshot."));
      return;
    }
    for (const [key, source] of [["now", "Company record at the time of the read"],
        ["first_submitted", "Originally submitted order"]]) {
      const fields = read.details[key];
      body.append(node("p", source));
      if (!fields || !Object.keys(fields).length) {
        const empty = fields ? "No displayed fields were returned." : "No snapshot saved.";
        body.append(node("p", empty));
        continue;
      }
      const list = node("dl");
      for (const [field, label] of Object.entries(labels)) {
        if (fields[field]) list.append(node("dt", label), node("dd", fields[field]));
      }
      body.append(list);
    }
  }
  const question = inspection.latest_question;
  if (question) {
    body.append(node("p", "Latest question sent · " + question.at));
    body.append(node("blockquote", question.text.replace(/^Order SIM-[^\\n]+\\n\\s*/i, "")));
    showRead("Last order read before that question", question.preceding_read);
  }
  if (!question
      || JSON.stringify(question.preceding_read) !== JSON.stringify(inspection.latest_read))
    showRead("Latest order read", inspection.latest_read);
  body.append(node("p", "A recorded read shows what the tool returned. It does not show "
    + "whether WASEL used those details in the question."));
}
function journey(changed) {
  if (!view) return;
  renderStory(false);
  const chapter = J.chapter && CHAPTERS[J.chapter], d = chapter ? delta() : null;
  const fresh = [];
  let justFinished = false;
  if (chapter && J.finished !== J.chapter) {
    chapter.steps.forEach(([, test], i) => {
      if (!J.ticked.includes(i) && test(d)) { J.ticked.push(i); fresh.push(i); }
    });
    if (chapter.steps.every(([, , extra], i) => extra || J.ticked.includes(i))) {
      J.finished = J.chapter;
      if (!J.done.includes(J.chapter)) J.done.push(J.chapter);
      J.result = chapterResult(d);
      justFinished = true;
    }
    if (fresh.length || justFinished) save();
  }
  const playing = chapter && J.finished !== J.chapter;
  if (chapter && !playing && $("pg-end").hidden) ending(J.result || chapterResult(d), justFinished);
  // Your move
  const flagged = d && [...d.events].reverse().find(e => /needs a person/.test(e.text));
  const agent = view.agent || null, live = view.live || null;
  const c = live && live.case;
  // Limit delivery cues to orders named in this chapter's events.
  const named = new Set((d ? d.events : []).flatMap(e => e.text.match(/#\\d+/g) || []));
  const delivered = J.chapter !== "order" && c && named.has(c.order)
    && c.company_status === "Delivered";
  const thinking = working || (playing && agent && agent.busy);
  // A scheduled check can track the driver after an instruction that needs no reply.
  // Older messages and intake chats may have only the case wait or reply buttons.
  const explicitAsk = m => asks(m) || Boolean(m.expects && m.expects !== "none");
  const awaited = (m, role) => m.expects !== "none" && (!agent || agent.awaited.includes(role));
  const turn = playing && !thinking && !delivered
    ? waiting(d, awaited) || waiting(d, explicitAsk) : null;
  const last = playing && !thinking && !delivered && !turn ? waiting(d) : null;
  let role = null, hint, mark = "circle-help", nudge = false;
  const acts = [];
  if (thinking) hint = "The agent is reading and deciding. Replies take a few seconds.";
  else if (!chapter) {
    hint = "Pick a chapter to begin. New here? Start with chapter 1."; mark = "play";
  }
  else if (!playing) { hint = "Done! Pick another chapter or situation, or keep writing in any "
    + "chat.";
    mark = "circle-check"; }
  else if (flagged) {
    // The event already carries the reason in one line (owner, 2026-12-02).
    const reason = flagged.text.replace(/^.*?needs a person:\\s*/, "").trim();
    hint = "The case needs a person now." + (reason ? " Reason: " + reason
      + (/[.!?…]$/.test(reason) ? "" : ".") : "");
    if (flagged.case)
      acts.push({label: "Open the case ↗", href: "/operations/cases/" + flagged.case});
  }
  else if (delivered) {
    if (c.is_open) {
      hint = "Delivery is recorded. Press +1 hour or +1 day to let the agent check the record.";
      mark = "clock"; nudge = true;
    } else {
      hint = "Delivery is recorded and the case is closed. Pick another chapter or situation.";
      mark = "circle-check";
    }
  }
  else if (turn) {
    role = turn;
    if (turn === "Branch manager" && live && live.case && live.case.has_pending_proposal) {
      hint = "The agent sent a decision report to the branch manager. You're the branch manager "
        + "now: reply in their chat. Approve it, change the terms, or reject it.";
      // After the scripted driver turn, point at the decision worth testing, quoting the
      // proposal the agent actually saved.
      if (J.chapter === "late" && simulatedHere(d)) {
        const plan = String(live.case.pending_solution || "").replace(/\\s+/g, " ").trim()
          .replace(/[.!]+$/, "");
        hint = "The agent asked the branch manager to decide. You're the branch manager now: "
          + "reply in their chat." + (plan ? " It proposes “" + (plan.length > 120
            ? plan.slice(0, 119) + "…" : plan) + "”." : "")
          + " Approve it, change the time, or decline the new address. Then see what the driver "
          + "receives.";
      }
    }
    else if (turn === "Shop owner" && live && live.intake
        && live.intake.phase === "awaiting_confirmation")
      hint = "The agent prepared the full order summary. You're the shop owner now: reply in "
        + "their chat. Confirm it or ask for a change.";
    else if (asks((d.msgs[turn] || []).slice(-1)[0]))
      hint = "The agent asked the " + turn.toLowerCase() + " a question with buttons. You're the "
        + turn.toLowerCase() + " now: tap one in their chat, or reply in your own words.";
    else
      hint = "The agent wrote to the " + turn.toLowerCase() + ". You're the " + turn.toLowerCase()
        + " now: reply in their chat.";
  }
  else if (J.chapter === "order" && !J.ticked.includes(0)) { role = "Shop owner";
    hint = "Tell the agent you want to send a parcel, or press New order in the shop "
      + "owner's chat."; }
  else if (last) { hint = "No reply required — advance time or update the shipment status."
    + " You can still reply in the " + last.toLowerCase() + "'s chat.";
    mark = "clock"; nudge = true; }
  else { hint = "Nothing is waiting for you. Press Handle now, +1 hour or +1 day to see what "
    + "happens next."; mark = "clock"; nudge = true; }
  if (playing && !thinking && !role && !flagged && J.chapter !== "order"
      && live && live.case && live.case.next_check_beirut) {
    const due = live.case.next_check_hours != null
      ? " (in " + live.case.next_check_hours + " h)." : ".";
    hint += " Next check: " + live.case.next_check_beirut + due;
  }
  if (playing && !thinking && !flagged && !delivered && J.chapter !== "order") {
    const markable = view.company_orders.slice(-10).filter(o => named.has(o.short) && o.status
      && !FINAL.includes(o.status));
    const driverReply = (d.msgs.Driver || []).findLast(m => m.who === "person");
    if (canRecordDelivery(c) && markable.some(o => o.number === c.order_number)
        && claimsDelivery(driverReply && driverReply.text)) {
      hint = (role ? hint + " " : "") +
        "First, check that the case is still open. Then press Mark " + c.order
        + " delivered here and see whether WASEL closes it.";
      acts.push({label: "Mark " + c.order + " delivered", number: c.order_number});
      nudge = false;
    } else if (!role && markable.length) {
      hint += " Delivered? Press Mark delivered here.";
      for (const o of markable)
        acts.push({label: "Mark " + o.short + " delivered", number: o.number});
    }
  }
  if (role) mark = ROLE_ICON[role] || mark;
  $("pg-avatar").innerHTML = ICONS[mark] || "";
  const guide = $("pg-guide");
  if (hint !== lastHint) {
    // Bold says who you are and what to do; the explanation after it is lighter (Moustafa,
    // 2026-12-03: the manager's hint was eight bold lines).
    const [head, rest] = splitHint(hint);
    guide.textContent = ""; guide.append(head);
    if (rest) guide.append(node("span", " " + rest, "more"));
    lastHint = hint;
    guide.classList.remove("swap"); void guide.offsetWidth; guide.classList.add("swap");
  }
  renderActs(acts);
  fold();
  renderEvidence(chapter ? live : null, J.chapter);
  renderInspection(J.chapter !== "order" && (!chapter || named.has(c && c.order)) ? c : null);
  renderBlocked(chapter && J.chapter !== "order" && !thinking ? c : null);
  renderAgent(c || null);
  if (!$("pg-end").hidden) renderOutcome(live);
  const asked = $("pg-asked");
  const lastMsg = playing && role && d ? lastAgentText(d.msgs[role]) : "";
  // A hint that already quotes the agent (the manager's proposal) needs no second quote.
  const excerpt = hint.includes("“") ? ""
    : lastMsg.replace(/SIM-[0-9a-f]+-(\\d+)/g, "#$1").replace(/\\s+/g, " ").trim();
  // Right under the hint that names who the agent wrote to, so the quote needs no label.
  asked.textContent = excerpt
    ? "“" + (excerpt.length > 150 ? excerpt.slice(0, 149) + "…" : excerpt) + "”" : "";
  asked.title = excerpt ? "The agent's last message to the " + role.toLowerCase() : "";
  // Offered only while this chapter's new case waits on the driver's first reply. Only a click
  // sends it; drawing, polling and reloading never do.
  const simulate = J.chapter === "late" && turn === "Driver" && !flagged && c && c.is_open
    && named.has(c.order) && !said(d.msgs.Driver || []) && !simSent.has(c.id) ? c.id : null;
  const goKey = JSON.stringify([role, simulate]);
  // Keep the same buttons across polls so keyboard focus stays where the player left it.
  if (goKey !== lastGo) {
    lastGo = goKey;
    const go = $("pg-go"); go.textContent = "";
    if (role) {
      const b = node("button", "Go to the " + role.toLowerCase() + "'s chat", "primary");
      b.type = "button"; b.onclick = () => focusComposer(threadOf(role));
      go.append(b);
    }
    if (simulate) {
      const sim = node("button", "Simulate driver reply", "simulate"); sim.type = "button";
      sim.onclick = () => simulateDriver(simulate, sim);
      go.append(sim, node("span", "A scripted update. If WASEL asks the manager, you decide.",
        "pg-sim-note"));
    }
  }
  const brief = $("pg-brief"); brief.textContent = "";
  if (playing && chapter.brief) brief.append(node("b", "Your role: "), chapter.brief);
  for (const b of document.querySelectorAll("[data-hours='1'], #pg-run"))
    b.classList.toggle("nudge", nudge);
  for (const t of Object.values(threads))
    t.box.classList.toggle("turn", t.box.dataset.role === turn);
  // Steps
  const steps = $("pg-steps"); steps.textContent = "";
  $("pg-steps-title").textContent = !chapter ? "Steps" : isChapter(J.chapter)
    ? "Chapter " + (CARDS.findIndex(c => c.dataset.story === J.chapter) + 1) + " steps"
    : "Situation steps";
  if (!chapter) steps.append(node("li", "Pick a chapter or a situation to see its steps."));
  const now = chapter ? chapter.steps.findIndex(([, , extra], i) =>
    !extra && !J.ticked.includes(i)) : -1;
  if (chapter) chapter.steps.forEach(([label, , extra], i) => {
    const ok = J.ticked.includes(i), li = node("li", "");
    li.className = (ok ? "ok" : "") + (playing && i === now ? " now" : "")
      + (extra ? " extra" : "") + (fresh.includes(i) ? " pop" : "");
    const box = node("span", "", "box"); if (ok) box.innerHTML = ICONS["circle-check"];
    li.append(box, label + (extra ? " (if it happens)" : "")); steps.append(li);
  });
  // Situations
  for (const card of SITS) {
    const key = card.dataset.story;
    const isOn = J.chapter === key && J.finished !== key, done = J.done.includes(key);
    card.toggleAttribute("aria-current", Boolean(isOn));
    card.classList.toggle("done", done);
    card.querySelector(".on").textContent = isOn ? "Playing" : done ? "Done" : "";
  }
  const on = SITS.find(c => J.chapter === c.dataset.story && J.finished !== c.dataset.story);
  $("pg-more-label").textContent = on ? "Playing: " + on.dataset.title
    : "More situations (" + SITS.length + ")";
  // Chapters
  for (const [n, card] of CARDS.entries()) {
    const key = card.dataset.story, steps = CHAPTERS[key].steps;
    const isOn = J.chapter === key && J.finished !== key, done = J.done.includes(key);
    card.toggleAttribute("aria-current", Boolean(isOn));
    card.classList.toggle("done", done);
    card.querySelector(".on").textContent = isOn ? "Playing" : done ? "Done" : "";
    card.querySelector(".n").innerHTML = done ? ICONS["circle-check"] : String(n + 1);
    const required = steps.filter(s => !s[2]).length;
    const reached = J.chapter === key ? steps.filter((s, i) => !s[2] && J.ticked.includes(i)).length
      : done ? required : 0;
    const meter = card.querySelector(".pg-meter"); meter.textContent = "";
    meter.setAttribute("aria-label", reached + " of " + required + " steps");
    for (let i = 0; i < required; i++) meter.append(node("i", "", i < reached ? "on" : ""));
    const button = card.querySelector("[data-start]");
    button.dataset.label = button.dataset.label || button.textContent;
    button.textContent = isOn ? "Restart chapter" : done ? "Play again" : button.dataset.label;
  }
  const count = CARDS.filter(c => J.done.includes(c.dataset.story)).length;
  const tried = SITS.filter(c => J.done.includes(c.dataset.story)).length;
  $("pg-score").textContent = (count === CARDS.length ? "All chapters done"
    : count + " of " + CARDS.length + " chapters done")
    + (tried ? " · " + tried + " of " + SITS.length + " situations" : "");
}
// What WASEL is doing: the case agent's steps and problems from its saved trace, redrawn only
// when they change, so a poll never moves the list the player is reading.
let agentKey = "", agentDrawn = null, agentCase = "";
function renderAgent(c) {
  const list = $("pg-agent"), steps = (c && c.agent_steps) || [];
  const key = JSON.stringify([c && c.id, steps, c && c.is_open, c && c.agent_working,
    c && c.agent_waiting, c && c.next_check]);
  if (key === agentKey) return;
  agentKey = key;
  if ((c && c.id || "") !== agentCase) { agentCase = c && c.id || ""; agentDrawn = null; }
  const atBottom = list.scrollHeight - list.scrollTop - list.clientHeight < 24;
  list.textContent = "";
  // Working while any wake runs; between wakes, whom it waits for and its next check
  // (Moustafa, 2026-12-04: it said "Idle" even mid-wake and while waiting on the driver).
  const state = $("pg-agent-state"), working = !!(c && c.agent_working);
  const waits = (c && c.agent_waiting || []).map(w => "the " + w.toLowerCase());
  const next = c && c.next_check ? "next check " + short(c.next_check) : "";
  state.textContent = !c ? "" : working ? "Working…" : !c.is_open ? "Closed"
    : waits.length ? "Waiting for " + waits.join(" and ") + (next ? " · " + next : "")
    : next ? "Waiting · " + next[0].toUpperCase() + next.slice(1) : "Nothing to do";
  state.className = "pg-agent-state" + (working ? " live" : "");
  if (!c) list.append(node("li", "No case yet. When a delivery case opens, WASEL's steps show "
    + "here as it works.", "none"));
  const before = agentDrawn === null ? steps.length : agentDrawn;
  agentDrawn = steps.length;
  for (const [i, s] of steps.entries()) {
    const li = node("li", "", (s.tone || "") + (i >= before ? " in" : ""));
    const at = node("time", short(s.at)); at.dateTime = s.at;
    const detail = [s.detail, s.when ? short(s.when) : ""].filter(Boolean).join(" ");
    li.append(node("span", (s.tone === "bad" ? "Problem: " : "") + s.title, "t"), at,
      node("span", detail, "d"));
    list.append(li);
  }
  if (atBottom || before !== steps.length) list.scrollTop = list.scrollHeight;
  const more = $("pg-agent-more"); more.textContent = "";
  if (c) {
    const hidden = (c.agent_steps_total || 0) - steps.length;
    if (hidden > 0) more.append(hidden + " earlier steps on the case page. ");
    const a = node("a", "Full timeline ↗"); a.href = "/operations/cases/" + c.id + "#timeline";
    a.target = "_blank"; more.append(a);
  }
}
function renderBlocked(c) {
  // The latest action a rule blocked, or a check that could not run, when nothing the player
  // can see happened since (Moustafa, 2026-12-03). Saved records only; no model call.
  const box = $("pg-blocked"), b = c && c.blocked;
  const key = b ? JSON.stringify(b) : "";
  if (box.dataset.key === key) return;
  box.dataset.key = key; box.textContent = ""; box.hidden = !b;
  if (!b) return;
  const a = node("a", "View event ↗"); a.href = b.href; a.target = "_blank";
  box.append(node("b", b.title + "."), " " + b.detail + " ", a);
}
function renderOutcome(live) {
  // The chapter result leads with what the case's records show, before message counts.
  const box = $("pg-outcome");
  if (!box) return;
  const c = live && live.case, o = c && c.id === (J.result && J.result.caseID) && c.outcome;
  const key = o ? JSON.stringify(o) : "";
  if (box.dataset.key === key) return;
  box.dataset.key = key; box.textContent = "";
  if (!o) return;
  box.append(node("b", o.text.replace(/SIM-[0-9a-f]+-(\\d+)/g, "#$1")));
  if (o.link) {
    const a = node("a", o.link + " ↗"); a.href = o.href; a.target = "_blank";
    box.append(" · ", a);
  } else if (o.state === "open") box.append(" · no recorded outcome yet");
}
function chapterResult(d) {
  // A chapter that ended in a case counts only that case's messages, not an order chat that
  // happened meanwhile (owner, 2026-11-30).
  const ended = [...d.events].reverse().find(e => e.case);
  const mine = (m) => agentSaid(m) && (!ended || m.case === ended.case);
  const people = Object.entries(d.msgs).filter(([, ms]) => ms.some(mine))
    .map(([r]) => r.toLowerCase());
  const sent = Object.values(d.msgs).reduce((n, ms) => n + ms.filter(mine).length, 0);
  const items = [];
  if (sent) items.push("The agent wrote " + sent + (sent === 1 ? " message" : " messages")
    + " to the " + people.join(", the ") + ".");
  for (const e of d.events.filter(e => !e.case).slice(-3)) items.push(e.text);
  if (ended) items.push(ended.text);
  return {items, caseID: ended ? ended.case : null};
}
function ending({items, caseID}, animate) {
  const end = $("pg-end"); end.textContent = "";
  const card = ALL.find(c => c.dataset.story === J.chapter);
  const title = node("h3", ""); title.innerHTML = ICONS["circle-check"];
  title.append((isChapter(J.chapter) ? "Chapter done: " : "Situation done: ")
    + card.dataset.title);
  const ul = document.createElement("ul");
  for (const item of items) ul.append(node("li", item.replace(/SIM-[0-9a-f]+-(\\d+)/g, "#$1")));
  const row = node("div", "", "row");
  const next = CARDS.find(c => !J.done.includes(c.dataset.story))
    || SITS.find(c => !J.done.includes(c.dataset.story));
  if (next) {
    const b = node("button", "Next: " + next.dataset.title, "primary"); b.type = "button";
    b.onclick = () => next.querySelector("[data-start]").click(); row.append(b);
  } else row.append(node("strong", "Everything played. Replay any, or write freely in any chat."));
  if (!isChapter(J.chapter) || !CARDS.some(c => !J.done.includes(c.dataset.story))) {
    const b = node("button", "Surprise me"); b.type = "button";
    b.onclick = surprise; row.append(b);
  }
  if (caseID) {
    const a = node("a", "Open the case"); a.href = "/operations/cases/" + caseID;
    a.target = "_blank"; row.append(a);
  }
  const outcome = node("p", "", "pg-outcome"); outcome.id = "pg-outcome";
  end.append(title, outcome, node("div", "What happened:"), ul, row);
  end.hidden = false; end.classList.remove("in");
  renderOutcome(view && view.live);
  if (animate) { void end.offsetWidth; end.classList.add("in"); $("pg-side").scrollTop = 0; }
}
function status(message, wrong) {
  // Order numbers as people say them (the simulator's "SIM-…-000001" is "#000001").
  $("pg-status").textContent = (message || "").replace(/SIM-[0-9a-f]+-(\\d+)/g, "#$1");
  $("pg-status").className = "pg-status" + (wrong ? " wrong" : "");
  // The side panel shows two lines at most; the whole message stays on hover.
  $("pg-status").title = $("pg-status").textContent;
}
const OFFLINE = "Can't reach the service right now. Check your connection, then try again.";
let postToken = TOKEN;
async function post(path, body, retry = true) {
  let response;
  try {
    response = await fetch(path + "?" + q, {method: "POST",
      headers: {"Content-Type": "application/json", "X-Wasel-Token": postToken},
      body: JSON.stringify(body)});
  } catch (error) { throw new Error(OFFLINE); }  // the browser's own words ("Failed to fetch")
  if (retry && response.status === 403 && response.headers.has("X-Wasel-Token")) {
    postToken = response.headers.get("X-Wasel-Token");
    return post(path, body, false);
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail
    : "Something went wrong (" + response.status + ").");
  return data;
}
if ($("pg-model-key")) {
  const input = $("pg-api-key"), save = $("pg-save-key"), remove = $("pg-remove-key");
  const feedback = $("pg-key-status");
  async function updateKey(key) {
    input.value = "";
    input.disabled = save.disabled = remove.disabled = true;
    feedback.textContent = key === null ? "Switching…" : "Checking your key…";
    try {
      const result = await post("/operations/playground/model-key", {key});
      remove.hidden = !result.personal;
      $("pg-model-key").classList.toggle("ready", !!result.personal);
      feedback.textContent = result.personal ? "Using your OpenRouter key."
        : "No key of yours yet. Add it above before you start a story.";
    } catch (error) { feedback.textContent = error.message; }
    finally { input.disabled = save.disabled = remove.disabled = false; }
  }
  save.addEventListener("click", () => updateKey(input.value));
  remove.addEventListener("click", () => updateKey(null));
  input.addEventListener("keydown", event => { if (event.key === "Enter") save.click(); });
}
function work(role) { working = {role, at: Date.now(), count: wasel}; paint(); }
async function act(path, body, message, role) {
  status(message || "Working…"); work(role || null);
  try {
    const data = await post(path, body); status(data.result || "");
    if (working) working.settled = Date.now();
    return data;
  }
  catch (error) { status(error.message, true); working = null; }
  finally { refresh(); }
}
let n = 0;
const id = () => "pg-" + Date.now() + "-" + (n++);
const say = (role, kind, fields) => act("/test-chat/event",
  Object.assign({sender: threads[role].sender, message_id: id(), kind}, fields),
  "Sent. The agent is reading…", role);
// The scripted driver turn. One message id per case, so a second click, a retried request or a
// click after reloading is the same message: the service and the chat both keep it once.
async function simulateDriver(caseID, button) {
  const t = threadOf("Driver");
  if (simSent.has(caseID) || !t || !t.sender) return;
  simSent.add(caseID); button.disabled = true;
  const c = view && view.live && view.live.case;
  const text = simDriver(c && c.id === caseID ? c.address : "");
  const sent = await act("/test-chat/event", {sender: t.sender,
    message_id: "pg-sim-driver-" + caseID, kind: "text", text},
    "Sent the scripted driver update. The agent is reading…", "Driver");
  if (!sent) { simSent.delete(caseID); lastGo = ""; paint(); }  // failed: offer it again
}
function node(tag, value, cls) {
  const el = document.createElement(tag); el.textContent = value;
  if (cls) el.className = cls; return el;
}
const short = (iso) => new Date(iso).toLocaleString([], {day: "numeric", month: "short",
  hour: "2-digit", minute: "2-digit"});
// Every agent reply ends the "writing…" wait; only real agent messages count as new.
const fromAgent = (thread) => thread.messages.filter(m => m.who === "wasel").length;
const noted = (thread) => thread.messages.filter(agentSaid).length;
function drawThread(t, thread) {
  if (thread.sender !== t.sender) { t.sender = thread.sender; t.seen = null; t.key = ""; }
  t.who.textContent = thread.name || "";
  t.text.disabled = !thread.sender;
  t.box.querySelector(".pg-compose button").disabled = !thread.sender;
  // Owner, 2026-12-02: say before anyone writes that staff hear from the agent first.
  const first = thread.role !== "Shop owner" && !thread.messages.some(agentSaid);
  t.text.placeholder = !thread.sender ? "No driver yet: start chapter 2, 3 or a situation."
    : "Write as the " + thread.role.toLowerCase() + (first ? " (the agent writes first)…" : "…");
  const typing = Boolean(working && working.role === thread.role);
  const count = noted(thread);
  if (t.seen === null) t.seen = count;
  const fresh = count - t.seen;
  t.badge.textContent = fresh > 0 ? fresh + " new" : "";
  t.box.classList.toggle("lit", fresh > 0);
  const key = JSON.stringify(thread.messages) + typing;
  if (key === t.key) return;
  t.key = key; t.log.textContent = "";
  // Only messages that arrived since the last drawing fade in; the first drawing is still.
  const before = t.drawn === null ? thread.messages.length : t.drawn;
  t.drawn = thread.messages.length;
  if (!thread.messages.length && !typing) t.log.append(node("p", thread.role === "Shop owner"
    ? "Nothing yet. Pick a chapter above, or press New order below."
    : !thread.sender ? "A story's order goes to the driver of the route covering the "
      + "customer's area. That driver's chat appears here."
    : "Nothing yet. The agent writes here when it needs this person.", "pg-empty"));
  for (const [index, entry] of thread.messages.entries()) {
    const box = document.createElement("div");
    box.className = "pg-msg " + entry.who + (index >= before ? " in" : "");
    // Order numbers as people say them, as elsewhere on the page (display only).
    const shown = entry.text.replace(/SIM-[0-9a-f]+-(\\d+)/g, "#$1");
    const lines = shown.split("\\n");
    if (entry.who === "wasel" && lines.length > 1)
      box.append(node("span", lines[0], "label"),
        document.createTextNode(lines.slice(1).join("\\n")));
    else box.textContent = MENUS[entry.text] || shown;
    if (entry.choices && entry.choices.length) {
      const row = document.createElement("div"); row.className = "choices";
      for (const choice of entry.choices) {
        const button = node("button", choice.title); button.type = "button";
        button.onclick = () => say(thread.role, "tap", {choice: choice.id, text: choice.title});
        row.append(button);
      }
      box.append(row);
    }
    const at = node("time", short(entry.at)); at.dateTime = entry.at; box.append(at);
    t.log.append(box);
    if (entry.who === "wasel" && REFUSALS[entry.text])
      t.log.append(node("p", REFUSALS[entry.text], "pg-aside"));
  }
  if (typing) t.log.append(node("div", "The agent is writing…", "pg-typing"));
  t.log.scrollTop = t.log.scrollHeight;
}
function paint(asked) {
  if (!view) return;
  // Done when the agent has written, or when the server, asked after the action finished,
  // says it has no work left for this shop (a quiet "wait" or "watch" sends nothing).
  const idle = view.agent && !view.agent.busy && working && working.settled
    && asked >= working.settled;
  if (working && (wasel > working.count || idle || Date.now() - working.at > 180000))
    working = null;
  for (const thread of view.threads)
    if (threads[thread.role]) drawThread(threads[thread.role], thread);
  journey();
}
function side() {
  const p = view.panel;
  $("pg-clock").textContent = short(p.simulator_time);
  const events = $("pg-events"); events.textContent = "";
  if (!view.events.length) events.append(node("li", "Nothing yet."));
  const shown = eventsDrawn === null ? view.events.length : eventsDrawn;
  eventsDrawn = view.events.length;
  // The newest few, the rest on request, so the orders stay near (Moustafa, 2026-12-03).
  const newest = view.events.map((e, i) => [i, e]).reverse();
  const more = $("pg-events-more");
  more.hidden = newest.length <= FEW_EVENTS;
  more.textContent = allEvents ? "Show the newest " + FEW_EVENTS
    : "Show all " + newest.length + " events";
  more.setAttribute("aria-expanded", String(allEvents));
  for (const [index, e] of allEvents ? newest : newest.slice(0, FEW_EVENTS)) {
    const li = document.createElement("li"); const at = node("time", short(e.at));
    if (index >= shown) li.className = "in";
    at.dateTime = e.at; const text = node("span", e.text + " ");
    if (e.case) {
      const a = node("a", "Open the case"); a.href = "/operations/cases/" + e.case;
      a.target = "_blank"; text.append(a);
    }
    li.append(at, text); events.append(li);
  }
  const list = $("pg-orders"); list.textContent = "";
  if (!view.company_orders.length) list.append(node("li", "No orders yet"));
  for (const o of view.company_orders.slice(-10).reverse()) {
    const li = node("li", o.short); li.title = o.number; list.append(li);
    if (o.status) li.append(node("span", o.status, "st"));
    // Play the company too: record the delivery a driver reported (owner, 2026-11-30).
    if (o.status && !FINAL.includes(o.status)) {
      const b = node("button", "Mark delivered"); b.type = "button";
      b.title = "The company records this order as Delivered";
      b.onclick = () => markDelivered(o.number);
      li.append(b);
    }
  }
  const facts = [["Open cases", p.open_coordination_cases ?? "coordination off"],
    ["Messages waiting", p.waiting_messages]];
  const dl = $("pg-facts"); dl.textContent = "";
  for (const [name, value] of facts) dl.append(node("dt", name), node("dd", String(value)));
  const c = view.company, line = $("pg-company"); line.textContent = "";
  if (c) {
    line.append("The whole pretend company today: ");
    // "1 order", not "1 orders" (QA, 2026-12-01).
    for (const [value, one, many] of [[c.branches, "branch", "branches"],
        [c.routes, "route", "routes"], [c.drivers, "driver", "drivers"],
        [c.shops, "shop", "shops"], [c.orders_today, "order", "orders"],
        [c.delivered_today, "delivered", "delivered"], [c.delayed_today, "delayed", "delayed"]])
      line.append(node("strong", String(value)), " " + (value === 1 ? one : many) + " · ");
    line.lastChild.textContent = line.lastChild.textContent.replace(/ · $/, ".");
  }
}
const FEW_EVENTS = 6;
let allEvents = false;
$("pg-events-more").onclick = () => { allEvents = !allEvents; if (view) side(); };
let unreachable = false;
async function refresh() {
  if (busy) return; busy = true;
  const asked = Date.now();
  try {
    const response = await fetch("/test-chat/state?" + q + "&sender="
      + encodeURIComponent(SHOP.owner));
    if (unreachable) { unreachable = false; status(""); }  // back: clear the notice
    if (response.status === 401) {
      location.href = "/sign-in?next=/operations/playground"; return;
    }
    if (response.ok) {
      view = await response.json();
      wasel = view.threads.reduce((sum, t) => sum + fromAgent(t), 0);
      paint(asked); side();
    }
  } catch (error) { unreachable = true; status(OFFLINE, true); }
  finally { busy = false; }
}
for (const t of Object.values(threads)) {
  const text = t.text;
  const send = () => {
    const value = text.value.trim(); if (!value || !t.sender) return;
    text.value = ""; say(t.box.dataset.role, "text", {text: value});
  };
  const read = () => {
    const thread = view && view.threads.find(x => x.role === t.box.dataset.role);
    if (thread) { t.seen = noted(thread); paint(); }
  };
  t.box.querySelector(".pg-compose button").onclick = send;
  text.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
  });
  t.box.addEventListener("focusin", read); t.box.addEventListener("click", read);
  for (const b of t.box.querySelectorAll("[data-menu]"))
    b.onclick = () => say(t.box.dataset.role, "menu", {menu: b.dataset.menu});
}
// One time move at a time (QA, 2026-12-01): overlapping clicks showed the earlier click's result.
const timeButtons = [$("pg-run"), ...document.querySelectorAll("[data-hours]")];
async function moveTime(button, body, message) {
  if (timeButtons.some(b => b.disabled)) return;
  for (const b of timeButtons) b.disabled = true;
  button.setAttribute("aria-busy", "true");
  try { await act("/test-chat/control", body, message); }
  finally { for (const b of timeButtons) b.disabled = false; button.removeAttribute("aria-busy"); }
}
$("pg-run").onclick = () => moveTime($("pg-run"), {action: "run_now"}, "Handling…");
for (const b of document.querySelectorAll("[data-hours]"))
  b.onclick = () => moveTime(b, {action: "advance", hours: Number(b.dataset.hours)},
    "Moving the clock…");
// Asked on the page itself: some browsers and embedded panes block confirm() pop-ups.
let freshArmed = null;
$("pg-fresh").onclick = async () => {
  const button = $("pg-fresh"), label = button.lastChild;
  if (!freshArmed) {
    const before = label.textContent;
    label.textContent = "Click again to clear the shop";
    button.classList.add("armed");
    freshArmed = setTimeout(() => {
      label.textContent = before; button.classList.remove("armed"); freshArmed = null;
    }, 4000);
    return;
  }
  clearTimeout(freshArmed); button.setAttribute("aria-busy", "true");
  status("Starting fresh…");
  try {
    await post("/operations/playground/fresh", {});
    remember(true, KEY, null); remember(false, KEY, null); remember(false, OLD_KEY, null);
    location.reload();
  }
  catch (error) {
    status(error.message, true); button.removeAttribute("aria-busy");
    button.classList.remove("armed"); freshArmed = null;
  }
};
// No story starts before the grader's own key is in use (owner, 2026-12-04).
function needKey() {
  const panel = $("pg-model-key");
  if (!panel || panel.classList.contains("ready")) return false;
  panel.open = true;
  panel.scrollIntoView({block: "start", behavior: "smooth"});
  $("pg-api-key").focus({preventScroll: true});
  $("pg-key-status").textContent = "Add your OpenRouter key first, then start the story.";
  return true;
}
for (const b of document.querySelectorAll("[data-start]")) b.onclick = async () => {
  if (needKey()) return;
  const story = b.dataset.start;
  begin(story);
  if (story === "order") return say("Shop owner", "menu", {menu: "order"});
  const data = await act("/test-chat/control", {action: "scenario", name: story},
    "Setting up the story…",
    story === "late" ? "Driver" : (SITUATIONS[story] && SITUATIONS[story].first) || "Shop owner");
  started(data);
};
// The invented order's facts for the story card, kept with the running story.
function started(data) {
  if (!data || !data.story) return;
  J.facts = data.story; save(); renderStory(true);
}
$("pg-own-copy").onclick = async () => {
  const prompt = $("pg-own-prompt"), feedback = $("pg-own-copy-status");
  try {
    await navigator.clipboard.writeText(prompt.value);
    feedback.textContent = "Prompt copied.";
  } catch (error) {
    prompt.focus(); prompt.select();
    feedback.textContent = "Copy the selected prompt.";
  }
};
$("pg-own-start").onclick = async () => {
  if (needKey()) return;
  const button = $("pg-own-start"), errors = $("pg-own-errors"), input = $("pg-own-text");
  const base = view && snapshot();
  errors.textContent = ""; button.disabled = true;
  button.textContent = "Checking story…";
  try {
    const data = await post("/test-chat/control", {action: "scenario", name: "own",
      story: input.value});
    status(data.result || "");
    registerOwn(data.own);
    begin("own", base, data.own);
    started(data);
    $("pg-own-panel").open = false;
    input.value = "";
    $("pg-story").querySelector("summary").focus();
    refresh();
  } catch (error) {
    for (const line of error.message.split("\\n")) errors.append(node("li", line));
  } finally {
    button.disabled = false;
    button.textContent = "Check and start";
  }
};
// The story card: everything the grader needs to play the running story, open when it starts.
let storyKey = "";
// The running story order's company record, from the live case once it is open.
function storyRecord() {
  const c = view && view.live && view.live.case, f = J.facts || {};
  const bare = x => String(x || "").replace(/^#/, "");
  return c && f.order && bare(c.order) === bare(f.order) ? c.company_record || [] : [];
}
function renderStory(openIt) {
  const box = $("pg-story"), info = J.chapter && STORYINFO[J.chapter];
  box.hidden = !info;
  if (!info) { storyKey = ""; return; }
  if (openIt) box.open = true;
  const record = storyRecord();
  const key = JSON.stringify([J.chapter, J.facts, info.title, record]);
  if (key === storyKey) return;
  storyKey = key;
  const sum = $("pg-story-sum"); sum.textContent = "";
  sum.append(node("b", info.title), " · " + info.brief);
  const body = $("pg-story-body"); body.textContent = "";
  const f = J.facts || {};
  const order = f.customer ? "Order #" + String(f.order).replace(/^#/, "") + " to " + f.customer
    + " in " + f.area + ", carried by " + f.driver + " (route " + f.route + "). "
    : f.order ? "Order " + f.order + ". " : "";
  body.append(node("h3", "What happened"), node("p", order + info.record));
  if (record.length) {
    // The company record itself, step by step with its time (owner, 2026-12-04): built-in and
    // custom stories alike, kept current as the story moves.
    body.append(node("h3", "Company record"));
    const ol = document.createElement("ol"); ol.className = "pg-record";
    for (const r of record) {
      const li = document.createElement("li");
      li.append(node("time", r.at_beirut), node("b", r.status
        + (r.reason ? ": " + r.reason : "")));
      const extra = [r.holder, r.detail].filter(Boolean).join(" · ");
      if (extra) li.append(node("span", extra, "who"));
      ol.append(li);
    }
    body.append(ol);
  }
  body.append(node("h3", "What each person knows"));
  const dl = document.createElement("dl");
  for (const [role, words] of Object.entries(info.knows)) {
    const dt = node("dt", role);
    if (role === info.first) dt.append(node("span", "WASEL writes first", "first"));
    dl.append(dt, node("dd", words));
  }
  body.append(dl);
  const good = document.createElement("details"); good.className = "pg-good";
  good.append(node("summary", "What a good result looks like"), node("p", info.good));
  body.append(good, node("p", "Only you see this card. WASEL sees the company record and the "
    + "chats.", "pg-story-note"));
}
// Surprise me: a situation not played yet (any, once all are played), never the current one.
function surprise() {
  const pool = SITS.filter(c => !J.done.includes(c.dataset.story) && c.dataset.story !== J.chapter);
  const from = pool.length ? pool : SITS.filter(c => c.dataset.story !== J.chapter);
  const card = from[Math.floor(Math.random() * from.length)];
  card.querySelector("[data-start]").click();
}
$("pg-surprise").onclick = surprise;
// The tour (owner, 2026-11-29): dims the page and lights one part at a time. Short (a welcome
// and the steps), shown once per browser, replayed from "Take the tour"; a step whose part is
// missing is skipped; the dimmed page cannot be clicked; focus stays in the tour card, Escape
// closes it and focus returns to where it was.
const TOUR = [
  {title: "Welcome to the playground", text: "You run an invented shop and play every person "
    + "in it: the shop owner, the driver, the branch manager and staff. The agent coordinates "
    + "them through WhatsApp. This tour takes about 30 seconds."},
  {at: "#pg-model-key", title: "First, your OpenRouter key", text: "Paste your own "
    + "OpenRouter key here and select Check and use key. The agent's replies are real model "
    + "calls made with it, so add it before you start a story."},
  {at: ".pg-stories", title: "Start with a chapter", text: "Three short chapters walk you "
    + "through what the agent does. Their steps tick off only when they really happen in your "
    + "shop."},
  {at: "#pg-own-panel", title: "Write your own story", text: "Use the example ideas and the "
    + "copyable prompt to turn a delivery situation you invent into a story you can play."},
  {at: ".pg-yours", title: "Your move", text: "This card always shows live saved state (draft "
    + "fields or case stage and trace link) and who you are right now. Write anything you like. "
    + "On a wide screen it stays beside the chats, with the clock and your shop's record, while "
    + "you scroll."},
  {at: ".pg-agent-card", title: "What WASEL is doing", text: "A short live timeline of the "
    + "case: when the agent wakes, reports to the manager, watches a promise or sets its next "
    + "check, and any problem it hits, such as a blocked action."},
  {at: ".pg-threads", title: "One chat per person", text: "Each box is one person's WhatsApp "
    + "chat. The chat the agent is waiting on shows Your turn. The agent's replies are real "
    + "model calls, so they take a few seconds."},
  {at: ".pg-bar", title: "Move the clock", text: "The pretend company keeps its own time. Press "
    + "+1 hour or +1 day to see what the agent does when nobody answers. Start fresh gives you "
    + "a clean shop."},
  {at: "#pg-more", title: "More to try", text: "Choose a wrong number, a refused cancellation "
    + "or a claimed approval. Surprise me picks one for you."},
];
const TOUR_SEEN = "pg-tour-seen";
const keep = (key, value) => { try {
  if (value === undefined) return localStorage.getItem(key); localStorage.setItem(key, value);
} catch (error) { return null; } };
let tourAt = -1, tourBack = null, tourSteps = [];
function tourPlace() {
  if (tourAt < 0) return;
  const step = tourSteps[tourAt], hole = $("pg-tour-hole"), card = $("pg-tour-card");
  const target = step.at && document.querySelector(step.at);
  const pad = 8;
  if (!target) {
    hole.classList.add("none");
    Object.assign(hole.style, {top: innerHeight / 2 + "px", left: innerWidth / 2 + "px",
      width: "0px", height: "0px"});
    Object.assign(card.style, {top: Math.max(12, (innerHeight - card.offsetHeight) / 2) + "px",
      left: Math.max(12, (innerWidth - card.offsetWidth) / 2) + "px"});
    return;
  }
  hole.classList.remove("none");
  const r = target.getBoundingClientRect();
  const h = card.offsetHeight, w = card.offsetWidth, gap = 14;
  const top = Math.max(r.top - pad, 4);
  let bottom = Math.min(r.bottom + pad, innerHeight - 4), y = bottom + gap;
  if (y + h > innerHeight - 12) y = top - gap - h;
  // No room below or above (a phone, or a part taller than the screen): the card sits at the
  // bottom and the light stops above it.
  if (innerWidth <= 700 || y < 12) {
    y = innerHeight - h - 12; bottom = Math.min(bottom, y - 10);
  }
  Object.assign(hole.style, {top: top + "px", left: r.left - pad + "px",
    width: r.width + pad * 2 + "px", height: Math.max(bottom - top, 0) + "px"});
  const x = Math.min(Math.max(12, r.left), innerWidth - w - 12);
  Object.assign(card.style, {top: y + "px", left: x + "px"});
}
// Bring a part into view with room for the card under it. An instant jump: smooth scrolling
// did not always run, and queued smooth scrolls overshot.
function tourReveal(target) {
  const r = target.getBoundingClientRect(), phone = innerWidth <= 700;
  if (r.top >= (phone ? 12 : 70) && r.bottom <= innerHeight - (phone ? 300 : 240)) return;
  const room = innerHeight - 300;
  scrollTo(0, Math.max(0, scrollY + r.top - (phone ? 16 : r.height < room ? 110 : 20)));
}
function tourShow(i) {
  tourAt = i;
  const step = tourSteps[i], card = $("pg-tour-card");
  $("pg-tour-count").textContent = (i + 1) + " of " + tourSteps.length;
  $("pg-tour-title").textContent = step.title;
  $("pg-tour-text").textContent = step.text;
  const dots = $("pg-tour-dots"); dots.textContent = "";
  tourSteps.forEach((_, n) => dots.append(node("i", "", n === i ? "on" : "")));
  $("pg-tour-back").hidden = i === 0;
  const last = i === tourSteps.length - 1;
  $("pg-tour-next").textContent = i === 0 ? "Show me" : last
    ? (J.done.length || J.chapter ? "Done" : "Start chapter 1") : "Next";
  $("pg-tour-skip").textContent = last ? "Close" : "Skip tour";
  const target = step.at && document.querySelector(step.at);
  if (target) tourReveal(target);
  card.classList.remove("in"); void card.offsetWidth; card.classList.add("in");
  tourPlace();
  card.focus({preventScroll: true});
}
function tourStart() {
  tourSteps = TOUR.filter(s => !s.at || document.querySelector(s.at));
  tourBack = document.activeElement;
  $("pg-more").open = false;
  pickerOpen = true; fold(); $("pg-side").scrollTop = 0;
  $("pg-tour").hidden = false;
  tourShow(0);
}
function tourEnd(startChapter) {
  if (tourAt < 0) return;
  tourAt = -1; keep(TOUR_SEEN, "1"); $("pg-tour").hidden = true;
  if (startChapter) CARDS[0].querySelector("button").click();
  else if (tourBack && tourBack.focus) tourBack.focus({preventScroll: true});
}
$("pg-tour-open").onclick = tourStart;
$("pg-tour-skip").onclick = () => tourEnd(false);
$("pg-tour-back").onclick = () => { if (tourAt > 0) tourShow(tourAt - 1); };
$("pg-tour-next").onclick = () => {
  if (tourAt < tourSteps.length - 1) return tourShow(tourAt + 1);
  tourEnd(!(J.done.length || J.chapter));
};
document.addEventListener("keydown", (e) => {
  if (tourAt < 0) return;
  if (e.key === "Escape") { e.preventDefault(); e.stopImmediatePropagation(); tourEnd(false); }
  else if (e.key === "ArrowRight") $("pg-tour-next").click();
  else if (e.key === "ArrowLeft" && tourAt > 0) tourShow(tourAt - 1);
  else if (e.key === "Tab") {
    const parts = [...$("pg-tour-card").querySelectorAll("button:not([hidden])")];
    const first = parts[0], last = parts[parts.length - 1], now = document.activeElement;
    if (e.shiftKey && (now === first || now === $("pg-tour-card"))) {
      e.preventDefault(); last.focus();
    } else if (!e.shiftKey && now === last) { e.preventDefault(); first.focus(); }
  }
}, true);
addEventListener("resize", tourPlace);
addEventListener("scroll", tourPlace, {passive: true});
if (!keep(TOUR_SEEN)) setTimeout(tourStart, 600);

// The situations menu closes after a pick, on a click outside it and on Escape.
const more = $("pg-more");
for (const card of SITS)
  card.querySelector("[data-start]").addEventListener("click", () => { more.open = false; });
document.addEventListener("click", (e) => { if (more.open && !more.contains(e.target))
  more.open = false; });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && more.open) {
  more.open = false; more.querySelector("summary").focus(); } });
setInterval(() => { if (!document.hidden) refresh(); }, 2000);
addEventListener("pageshow", (e) => { if (e.persisted) refresh(); });
refresh();
</script>"""
