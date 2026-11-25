"""The hosted service's sign-in page (GA1-GA4), in the soft operations look."""

from html import escape

from wasel_runtime.icons import icon

STYLE = """
body.sign-in{display:grid;place-items:center;min-height:100vh;padding:24px}
.sign-card{width:min(420px,100%);background:var(--paper);border-radius:var(--radius);
box-shadow:var(--raised);padding:30px 28px}
.sign-card .brand{display:flex;gap:.5rem;align-items:center;font-weight:800;font-size:20px;
margin:0 0 4px}
.sign-card .brand .icon{color:var(--accent)}
.sign-card p{color:var(--muted);margin:0 0 18px}
.sign-card label{display:block;font-weight:650;margin:14px 0 6px}
.sign-card input{width:100%;min-height:44px}
.sign-card button{width:100%;margin-top:20px;min-height:46px}
.sign-card .wrong{color:var(--red);font-weight:650;margin:12px 0 0}
.sign-card .hint{font-size:13px;margin:18px 0 0}
"""


def render(*, next: str, error: str | None, base_style: str) -> str:
    wrong = f"<p class='wrong' role='alert'>{escape(error)}</p>" if error else ""
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>Sign in · WASEL</title><style>{base_style}{STYLE}</style></head>"
        "<body class='sign-in'><main class='sign-card'>"
        f"<h1 class='brand'>{icon('route')}WASEL</h1>"
        "<p>The delivery coordination agent, with invented shops and orders.</p>"
        "<form method='post' action='/sign-in'>"
        f"<input type='hidden' name='next' value='{escape(next)}'>"
        "<label for='name'>Name</label>"
        "<input id='name' name='name' autocomplete='username' required autofocus>"
        "<label for='password'>Password</label>"
        "<input id='password' name='password' type='password' "
        "autocomplete='current-password' required>"
        f"{wrong}<button class='primary' type='submit'>Sign in</button></form>"
        "<p class='hint'>Course graders: the test account is in the project's README. It "
        "opens the playground with a shop of your own.</p>"
        "</main><script src='/operations/assets/buttons.js' defer></script></body></html>"
    )
