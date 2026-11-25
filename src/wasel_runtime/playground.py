"""The playground's invented shops (owner, 2026-11-25, GA3).

A shop is one invented merchant the coordination agent watches, with the people of its pickup
branch: the shop owner (its WhatsApp sender), a driver, the Branch Manager and branch staff. Shops
are worked out from the settings and the simulator's accounts, so the local demo has its one
fixture shop and the hosted service has a pool (`deploy/playground.toml`, made by
`python -m wasel_runtime.playground write`).

Each grader sign-in leases the shop used least recently and sees only what happened in it since
the lease, so graders never see each other's chats. A lease is recorded in the operations action
log (`playground_shop`), so it survives a restart. Staff may open any shop.
"""

import json
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

LEASE = "playground_shop"
POOL_PREFIX = "shop-"
POOL_SIZE = 30


@dataclass(frozen=True)
class Shop:
    merchant_id: str
    name: str
    branch: str
    owner: str  # the shop's WhatsApp sender
    driver_reference: str  # the parcel holder the simulator reaches at synthetic:<reference>
    manager: str | None
    staff: str | None

    @property
    def driver(self) -> str:
        return f"synthetic:{self.driver_reference}"

    def people(self) -> list[tuple[str, str]]:
        """`(role, sender)` in the order the page shows them."""
        found = [("Shop owner", self.owner), ("Driver", self.driver)]
        if self.manager:
            found.append(("Branch manager", self.manager))
        if self.staff:
            found.append(("Branch staff", self.staff))
        return found

    def senders(self) -> set[str]:
        return {sender for _, sender in self.people()}


def shops(service) -> list[Shop]:
    """The shops the coordination agent watches (every shop when it names none), each with a
    contact and a pickup branch."""
    settings = service.settings
    company = service.company
    if not hasattr(company, "catalogs"):
        return []
    accounts, _ = company.catalogs
    managers = {m.branch_id: m.recipient.recipient_reference for m in settings.branch_managers}
    staff = {m.branch_id: m.recipient.recipient_reference for m in settings.branch_staff}
    watched = set(settings.service.coordination_merchants)
    found = []
    for merchant in accounts.merchants:
        contact, pickup = merchant.coordination_contact, merchant.pickup
        if (watched and merchant.merchant_id not in watched) or contact is None or pickup is None:
            continue
        branch = pickup.pickup_branch_id
        found.append(
            Shop(
                merchant_id=merchant.merchant_id,
                name=merchant.display_name,
                branch=branch,
                owner=contact.recipient_reference,
                driver_reference=f"{merchant.merchant_id}-driver",
                manager=managers.get(branch),
                staff=staff.get(branch),
            )
        )
    return found


def since(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def shop(service, merchant_id: str | None) -> Shop | None:
    return next((s for s in shops(service) if s.merchant_id == merchant_id), None)


def lease(service, name: str) -> tuple[str, str] | None:
    """Give a grader session the shop used least recently; `(merchant_id, since)`."""
    found = shops(service)
    if not found:
        return None
    # Wall time, like the saved channel's: the simulator clock may have been moved ahead.
    now = datetime.now(UTC).isoformat()
    with service.database.transaction(write=True) as con:
        last = {
            row[0]: row[1]
            for row in con.execute(
                "SELECT target, MAX(at) FROM operations_actions WHERE action=? GROUP BY target",
                (LEASE,),
            )
        }
        chosen = min(found, key=lambda s: (last.get(s.merchant_id) or "", s.merchant_id))
        con.execute(
            "INSERT INTO operations_actions (action_id, actor, action, target, result, detail, at) "
            "VALUES (?,?,?,?,?,?,?)",
            (str(uuid4()), name[:80], LEASE, chosen.merchant_id, "done", None, now),
        )
    return chosen.merchant_id, now


def orders(chat, shop: Shop) -> list[str]:
    """The shop's orders in the simulator, oldest first."""
    with chat.company.state.transaction() as con:
        return [
            row["number"]
            for row in con.execute(
                "SELECT number FROM orders WHERE merchant=? ORDER BY rowid", (shop.merchant_id,)
            )
        ]


# One-click starts for the guided stories on the page: a new website order and the company
# event that makes the coordination agent step in. Invented words only.
SCENARIOS = {
    "late": (
        "delay",
        {"reason": "The driver could not reach the customer"},
        "Driver",
    ),
    "cancel": (
        "cancel_rejected",
        {"reply": "The parcel is already out for delivery, so it cannot be cancelled"},
        "Shop owner",
    ),
}


def scenario(chat, shop: Shop, name: str) -> dict:
    if name not in SCENARIOS:
        raise ValueError("Unknown story.")
    action, words, turn_to = SCENARIOS[name]
    number = chat.company.state.add_portal_order(shop.merchant_id)
    values = words | {"number": number, "driver": shop.driver_reference, "sender": shop.owner}
    done = chat.control(action, values)
    return {"result": f"Website order {number} added. " + done, "number": number, "next": turn_to}


# The hosted pool: generated files, so the shops never drift from one another.


def pool_accounts(base: dict, count: int = POOL_SIZE) -> dict:
    """The fixture accounts plus `count` invented shops, each with its own branch."""
    merchants = list(base["merchants"])
    accounts = [a for a in base["accounts"] if a["actor_id"] != "fixture-coordination-actor"]
    for n in range(1, count + 1):
        shop_id = f"{POOL_PREFIX}{n:02d}"
        merchants.append(
            {
                "merchant_id": shop_id,
                "display_name": f"Playground Shop {n:02d}",
                "defaults": {},
                "pickup": {
                    "pickup_address": f"Invented pickup street {n}, Playground Area {n:02d}",
                    "pickup_branch_id": f"{shop_id}-branch",
                },
                "coordination_contact": {
                    "channel": "whatsapp",
                    "recipient_reference": f"{shop_id}-owner",
                },
            }
        )
        accounts.append(
            {
                "actor_reference": f"{shop_id}-owner",
                "actor_id": f"{shop_id}-actor",
                "entry_mode": "merchant",
                "merchant_ids": [shop_id],
            }
        )
    accounts.append(
        {
            "actor_reference": "fixture-coordination-sender",
            "actor_id": "fixture-coordination-actor",
            "entry_mode": "data_entry",
            "merchant_ids": [m["merchant_id"] for m in merchants],
        }
    )
    return {"merchants": merchants, "accounts": accounts}


def pool_branches(count: int = POOL_SIZE) -> str:
    """The TOML tables giving each shop's branch its limits, manager and staff."""
    parts = []
    for n in range(1, count + 1):
        branch = f"{POOL_PREFIX}{n:02d}-branch"
        for table, recipient in (
            ("pickup_recipients", f"synthetic:{POOL_PREFIX}{n:02d}-manager"),
            ("branch_managers", f"synthetic:{POOL_PREFIX}{n:02d}-manager"),
            ("branch_staff", f"synthetic:{POOL_PREFIX}{n:02d}-staff"),
        ):
            parts.append(
                f'[[{table}]]\nbranch_id = "{branch}"\n'
                f'recipient = {{ channel = "whatsapp", recipient_reference = "{recipient}" }}\n'
            )
        parts.append(
            f'[[coordination_limits]]\nbranch_id = "{branch}"\n'
            "late_limit_hours = 72\nno_action_limit_hours = 72\n"
        )
    return "\n".join(parts)


GRADER_NAME = "grader"
# Published for the course graders (GA1, accepted risk GA2); only its hash is in the settings.
GRADER_PASSWORD = "wasel-playground-2026"
GRADER_SALT = "wasel-grader"
HEADER = (
    "# The hosted playground's settings (GA1-GA4), generated from service.toml by\n"
    "# `python -m wasel_runtime.playground write`; do not edit by hand. Supply\n"
    "# WASEL_SESSION_SECRET, WASEL_STAFF_ACCOUNTS and WASEL_PUBLIC_HOSTS through the environment.\n"
)


def pool_settings(base: str, count: int = POOL_SIZE) -> str:
    """`deploy/service.toml` turned into the hosted playground's settings."""
    from wasel_runtime.access import hash_password

    names = ["fixture-merchant"] + [f"{POOL_PREFIX}{n:02d}" for n in range(1, count + 1)]
    lines = []
    for line in base.splitlines():
        if line.startswith("accounts_file ="):
            line = 'accounts_file = "playground-accounts.json"'
        elif line.startswith("coordination_merchants ="):
            line = "coordination_merchants = [" + ", ".join(f'"{n}"' for n in names) + "]"
        lines.append(line)
    grader = hash_password(GRADER_PASSWORD, salt=GRADER_SALT)
    return (
        HEADER
        + "\n".join(lines).rstrip()
        + "\n\n[service.sign_in]\n"
        + f'grader_name = "{GRADER_NAME}"\n'
        + f'grader_password_hash = "{grader}"\n'
        + "session_hours = 168\n\n"
        + pool_branches(count)
    )


def write(deploy: Path, examples: Path, count: int = POOL_SIZE) -> list[Path]:
    """Write `deploy/playground-accounts.json` and `deploy/playground.toml`."""
    base = json.loads((examples / "accounts.json").read_text(encoding="utf-8"))
    accounts = deploy / "playground-accounts.json"
    accounts.write_text(
        json.dumps(pool_accounts(base, count), ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8",
    )
    settings = deploy / "playground.toml"
    settings.write_text(
        pool_settings((deploy / "service.toml").read_text(encoding="utf-8"), count),
        encoding="utf-8",
    )
    return [accounts, settings]


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] != ["write"]:
        print("usage: python -m wasel_runtime.playground write", file=sys.stderr)
        return 2
    root = Path(__file__).resolve().parents[2]
    for path in write(root / "deploy", root / "examples"):
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
