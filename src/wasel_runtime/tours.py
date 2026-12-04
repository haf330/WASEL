"""Short guided tours of the pages a grader visits after the Playground (owner, 2026-12-04).

Like the Playground's tour: the page dims and one part at a time is lit, with a card that says
what it is for. A tour opens by itself the first time a browser visits that page and replays
from its "Take the tour" button. `static/tour.js` draws it; `case_pages.nav` adds the steps to
the pages listed here. A step whose part is missing on the page (an empty section, a part only
staff see) is skipped. Words only; a tour reads and changes nothing.

Each step is a title, a text and, except for a welcome, `at`: a CSS selector. A heading lights
the section it heads.
"""

import json
from html import escape

TOURS = {
    "operations": {
        "path": "/operations",
        "steps": [
            {
                "title": "The Overview",
                "text": "This is where staff start their day with the coordination agent: what "
                "needs a person, which cases are open and what just happened. This tour takes "
                "about 20 seconds.",
            },
            {
                "at": "#needs-you",
                "title": "Needs you",
                "text": "Cases where the agent stopped and handed over to a person, with the "
                "reason. Red is used only for this, so it is always the loudest part of the page.",
            },
            {
                "at": "#cases",
                "title": "Open cases",
                "text": "Every case the agent is working on: its order, stage, who it waits on "
                "and when it looks again. Open one to read its whole story.",
            },
            {
                "at": ".ages",
                "title": "How long cases stay open",
                "text": "Open cases by age. Cases open for more than three days deserve a look "
                "at their timelines.",
            },
            {
                "at": "#activity",
                "title": "Activity",
                "text": "The latest real events, newest first: cases opened, messages, company "
                "steps and closes. It updates by itself.",
            },
        ],
    },
    "cases": {
        "path": "/operations/cases/",
        "steps": [
            {
                "title": "One case",
                "text": "Everything about one delivery case: the company record, every message "
                "and every step the agent took. The agent sees only the record and the chats.",
            },
            {
                "at": ".stages",
                "title": "Where the case is",
                "text": "Five steps from opening to closing. The current one is marked; a closed "
                "case shows them all done.",
            },
            {
                "at": "#now-title",
                "title": "Now",
                "text": "What is true right now: the stage, who the case waits on, the next "
                "check and any flag.",
            },
            {
                "at": "#timeline",
                "title": "Timeline",
                "text": "The case's story, oldest first: messages both ways, company steps, the "
                "agent's decisions, manager reports and any action a rule blocked. Use the "
                "filter to show one kind.",
            },
            {
                "at": "#checks",
                "title": "Checks",
                "text": "WASEL's message rules for this case, checked by code: a broken rule or a "
                "question past its limit shows here.",
            },
            {
                "at": "#rating",
                "title": "Rate the agent",
                "text": "Staff rate the agent's messages here. Ratings feed Agent quality.",
            },
        ],
    },
    "outcomes": {
        "path": "/operations/outcomes",
        "steps": [
            {
                "title": "Outcomes",
                "text": "Is the agent getting cases to a good end? Numbers for the last 7 or 30 "
                "days, each linked to the cases behind it.",
            },
            {
                "at": "#flow",
                "title": "Case flow",
                "text": "Where the period's cases went after they opened: solved without the "
                "manager, reported, handed to staff or still open. Follow the widest band that "
                "does not end in Closed.",
            },
            {
                "at": "#trends",
                "title": "Trends",
                "text": "Cases opened and closed day by day. A widening gap means the backlog "
                "grows.",
            },
            {
                "at": "#breakdown",
                "title": "Breakdown",
                "text": "How long each kind of case takes to close, and why cases were handed "
                "to staff, so one weak kind stands out.",
            },
            {
                "at": "#cases",
                "title": "The cases behind the numbers",
                "text": "Every number above links here. Each case opens its timeline.",
            },
        ],
    },
    "quality": {
        "path": "/operations/quality",
        "steps": [
            {
                "title": "Agent quality",
                "text": "Is the agent doing good work, not only finishing cases? Early signs, "
                "people's reviews and the judge's grades.",
            },
            {
                "at": "#trends",
                "title": "Trends",
                "text": "Warning signs day by day, such as broken message rules and plans the "
                "manager changed or declined. A rise often comes before failures.",
            },
            {
                "at": "#needs-review",
                "title": "Needs review",
                "text": "What a person should look at now: broken message rules, stuck cases "
                "and agent messages waiting for a rating.",
            },
            {
                "at": "#judge-sample",
                "title": "Judge sample",
                "text": "Closed real cases graded by the same judge as a release, to see whether "
                "real cases pass as often as the tests did.",
            },
            {
                "at": "#signs",
                "title": "Leading signs per case",
                "text": "Per case, for each agent version: wakes, questions, repeated "
                "questions, refused actions and rejected drafts. More work for each case is an "
                "early warning.",
            },
            {
                "at": "#ratings-title",
                "title": "Ratings",
                "text": "Staff ratings of agent messages, compared with the message grader and "
                "with each other.",
            },
        ],
    },
    "testing": {
        "path": "/operations/testing",
        "steps": [
            {
                "title": "Testing and releases",
                "text": "Is a change safe to ship? Each release plays sealed test stories and "
                "must pass a bar before it goes live.",
            },
            {
                "at": "#releases",
                "title": "Releases",
                "text": "Each release's scores, oldest first. The dashed line is the bar the "
                "next release must reach.",
            },
            {
                "at": "#judge",
                "title": "The release judge",
                "text": "How the model that grades each play compares with a person's grades. "
                "It is stricter than a person.",
            },
            {
                "at": "#why",
                "title": "Why tries failed",
                "text": "Failure reasons by version, and how each test story did in each version.",
            },
            {
                "at": "#test-results",
                "title": "Test results",
                "text": "Runs of invented stories against the agent and how each play went. "
                "These runs cost money, so they are started by hand.",
            },
        ],
    },
}


def block(page: str) -> str:
    """The tour's steps and script for a page, or nothing for a page without a tour."""
    tour = TOURS.get(page)
    if tour is None:
        return ""
    # The steps ride on the script tag as an attribute, so the pages keep no inline script.
    data = escape(json.dumps({"page": page, **tour}, ensure_ascii=False), quote=True)
    return f"<script src='/operations/assets/tour.js' data-tour='{data}' defer></script>"
