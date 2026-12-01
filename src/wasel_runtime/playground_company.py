"""The hosted playground's pretend company (owner, 2026-11-26, GA5-GA7).

Its shape follows the real company's route plan, which stays out of this repository: 7 branches,
61 routes with one driver each, about 35 extra drivers, and roughly 15-35 orders a day per
route. Branch regions and place names are public Lebanese geography; every person and shop is
invented here (GA5), from fixed lists and a fixed seed, so the files never change unless this
module does.

`build()` returns the whole company as plain data; `wasel_runtime.playground` writes it into
the hosted settings, accounts and geography files, and reads it back at run time to pick a
story's route driver (GA7) and to run other shops' orders in the background (GA6).
"""

import random

SEED = 2026_11_26
PLAYGROUND_SHOPS = 30  # watched by the coordination agent; one per grader session
OTHER_SHOPS = 24  # their orders run in the background; the agent never opens cases for them

# (branch id, name, route code, routes, extra drivers, public place names it serves)
BRANCHES = (
    (
        "beirut-moto",
        "Beirut Moto",
        "BM",
        15,
        9,
        (
            "Achrafieh", "Gemmayzeh", "Mar Mikhael", "Hamra", "Ras Beirut", "Verdun",
            "Mazraa", "Tariq El Jdideh", "Badaro", "Furn El Chebbak", "Ain El Remmaneh",
            "Bourj Hammoud", "Sin El Fil", "Dekwaneh", "Ras El Nabeh", "Downtown Beirut",
            "Manara", "Raouche", "Zarif", "Sodeco", "Karantina", "Saifi", "Ain El Mreisseh",
            "Koraytem", "Msaytbeh", "Basta", "Mousseitbeh", "Geitawi", "Rmeil", "Daoura",
        ),
    ),
    (
        "beirut-cars",
        "Beirut Cars",
        "BC",
        14,
        8,
        (
            "Hazmieh", "Baabda", "Hadath", "Chiyah", "Ghobeiry", "Haret Hreik", "Bir Hassan",
            "Jnah", "Khaldeh", "Choueifat", "Aramoun", "Bchamoun", "Dbayeh", "Jal El Dib",
            "Antelias", "Zalka", "Jdeideh", "Fanar", "Mansourieh", "Broummana", "Beit Mery",
            "Bikfaya", "Naccache", "Rabieh", "Mtayleb", "Ain Saadeh", "Bsalim", "Kfarshima",
            "Laylakeh", "Burj El Barajneh",
        ),
    ),
    (
        "keserwan",
        "Keserwan",
        "KS",
        6,
        4,
        (
            "Jounieh", "Kaslik", "Zouk Mosbeh", "Zouk Mikael", "Ghazir", "Sarba", "Adma",
            "Harissa", "Ajaltoun", "Faqra", "Jbeil", "Amchit", "Nahr Ibrahim", "Tabarja",
            "Safra", "Ballouneh", "Achkout", "Raifoun",
        ),
    ),
    (
        "jiyeh",
        "Jiyeh",
        "JY",
        3,
        2,
        (
            "Jiyeh", "Damour", "Naameh", "Barja", "Chhim", "Beiteddine", "Deir El Qamar",
            "Baakline", "Aley", "Bhamdoun",
        ),
    ),
    (
        "ghazieh",
        "Ghazieh",
        "GZ",
        7,
        4,
        (
            "Saida", "Ghazieh", "Abra", "Haret Saida", "Maghdouche", "Sarafand", "Zahrani",
            "Nabatieh", "Tyre", "Jezzine", "Ain El Delb", "Miyeh W Miyeh", "Adloun",
            "Kfar Remen", "Marjayoun", "Bint Jbeil",
        ),
    ),
    (
        "bekaa",
        "Bekaa",
        "BQ",
        7,
        4,
        (
            "Zahle", "Chtaura", "Bar Elias", "Majdal Anjar", "Taalabaya", "Rayak", "Baalbek",
            "Hermel", "Jeb Jannine", "Qab Elias", "Saadnayel", "Ferzol", "Machghara",
            "Anjar", "Kamed El Lawz", "Sohmor",
        ),
    ),
    (
        "tripoli",
        "Tripoli",
        "TR",
        9,
        4,
        (
            "Tripoli", "El Mina", "Dam Wal Farz", "Abou Samra", "Bahsas", "Koura", "Batroun",
            "Chekka", "Zgharta", "Halba", "Akkar El Atika", "Minyeh", "Bechmizzine",
            "Amioun", "Ehden", "Bebnine", "Kfarhazir", "Qalamoun",
        ),
    ),
)  # fmt: skip

FIRST = (
    "Rami", "Karim", "Fadi", "Ziad", "Walid", "Bassel", "Omar", "Tarek", "Hadi", "Jad",
    "Nabil", "Samir", "Elie", "Georges", "Charbel", "Marwan", "Wissam", "Khaled", "Ali",
    "Hassan", "Mahmoud", "Youssef", "Imad", "Anthony", "Rabih", "Ziyad", "Majed", "Bilal",
    "Firas", "Joe", "Nadim", "Sami", "Rony", "Antoine", "Ibrahim", "Malek", "Kamal", "Fouad",
)  # fmt: skip
WOMEN = (
    "Rana", "Lina", "Maya", "Nour", "Rima", "Dana", "Hiba", "Zeina", "Carla", "Joelle",
    "Mira", "Sara", "Layal", "Nadine", "Rita", "Yara", "Ghina", "Lara", "Tala", "Jana",
)  # fmt: skip
LAST = (
    "Haddad", "Khoury", "Saade", "Nassar", "Aoun", "Hajj", "Fares", "Karam", "Daher",
    "Salameh", "Mansour", "Chahine", "Rizk", "Sleiman", "Hamdan", "Zein", "Moussa",
    "Bitar", "Najjar", "Azar", "Kassab", "Tannous", "Jaber", "Assaf", "Harb", "Sabbagh",
    "Ghanem", "Hobeika", "Maalouf", "Atallah", "Srour", "Chamoun", "Awad", "Yammine",
)  # fmt: skip
CATEGORIES = (
    "Cosmetics", "Shoes", "Phone Accessories", "Kids Clothes", "Perfumes", "Home Decor",
    "Sweets", "Books", "Sportswear", "Jewelry", "Pet Supplies", "Electronics", "Bags",
    "Organic Food", "Flowers", "Toys", "Watches", "Coffee", "Abayas", "Gifts",
)  # fmt: skip
STREETS = (
    "Main Street", "Church Street", "Mosque Street", "Old Road", "Highway Road",
    "School Street", "Market Street", "Bakery Street", "Pharmacy Street", "Square",
)  # fmt: skip
PREFIXES = ("03", "70", "71", "76", "78", "79", "81")
# The amount to collect, in USD: the 5th, 15th, ... 95th percentiles of the company's
# September 2026 orders with a USD amount (median 25), so an even pick follows that month's
# spread. Order export study, aggregates only (2026-11-28).
COD_PRICES_USD = (10, 14, 18, 20, 24, 28, 34, 44, 63, 118)


def _person(rng, used, women=False) -> str:
    while True:
        name = f"{rng.choice(WOMEN if women else FIRST)} {rng.choice(LAST)}"
        if name not in used:
            used.add(name)
            return name


def build() -> dict:
    """The whole pretend company, the same on every run."""
    rng = random.Random(SEED)
    used: set[str] = set()
    branches = []
    for branch_id, name, code, route_count, extra, places in BRANCHES:
        routes = []
        for n in range(route_count):
            route = f"{code}{n + 1:02d}"
            routes.append(
                {
                    "id": route,
                    "areas": list(places[n::route_count]),
                    "driver": {"reference": f"driver-{route.lower()}", "name": _person(rng, used)},
                }
            )
        branches.append(
            {
                "id": branch_id,
                "name": name,
                "routes": routes,
                "extra_drivers": [
                    {"reference": f"driver-{code.lower()}x{n + 1}", "name": _person(rng, used)}
                    for n in range(extra)
                ],
                "manager": {
                    "reference": f"synthetic:manager-{branch_id}",
                    "name": _person(rng, used, women=len(branches) % 2 == 0),
                },
                "staff": [
                    {
                        "reference": f"synthetic:staff-{branch_id}-{k + 1}",
                        "name": _person(rng, used, women=k == 0),
                    }
                    for k in range(2)
                ],
            }
        )
    shops = []
    for n in range(PLAYGROUND_SHOPS + OTHER_SHOPS):
        playground = n < PLAYGROUND_SHOPS
        branch = branches[n % len(branches)]
        route = branch["routes"][rng.randrange(len(branch["routes"]))]
        shop_id = f"shop-{n + 1:02d}" if playground else f"store-{n - PLAYGROUND_SHOPS + 1:02d}"
        owner = _person(rng, used, women=rng.random() < 0.5)
        category = CATEGORIES[n % len(CATEGORIES)]
        shops.append(
            {
                "id": shop_id,
                "name": f"{owner.split()[0]}'s {category}",
                "owner": owner,
                "playground": playground,
                "branch": branch["id"],
                "pickup_address": f"{rng.choice(STREETS)}, {rng.choice(route['areas'])}",
            }
        )
    for branch in branches:
        _distinct_office(branch, used)
    return {"branches": branches, "shops": shops}


def _distinct_office(branch: dict, used: set[str]) -> None:
    """A branch's manager and staff never share a first name (QA, 2026-12-01: two Nadines at
    Beirut Moto). Only a clashing person is renamed, after every draw, so no other name moves."""
    firsts = {branch["manager"]["name"].split()[0]}
    for person in branch["staff"]:
        first, last = person["name"].split(maxsplit=1)
        if first in firsts:
            names = WOMEN if first in WOMEN else FIRST
            person["name"] = next(
                f"{n} {last}" for n in names if n not in firsts and f"{n} {last}" not in used
            )
            used.add(person["name"])
        firsts.add(person["name"].split()[0])


def drivers(company: dict) -> dict[str, dict]:
    """Every driver by reference, with their branch and route (None for an extra driver)."""
    found = {}
    for branch in company["branches"]:
        for route in branch["routes"]:
            found[route["driver"]["reference"]] = route["driver"] | {
                "branch": branch["id"],
                "branch_name": branch["name"],
                "route": route["id"],
            }
        for driver in branch["extra_drivers"]:
            found[driver["reference"]] = driver | {
                "branch": branch["id"],
                "branch_name": branch["name"],
                "route": None,
            }
    return found


def customer(rng: random.Random, branch: dict) -> tuple[dict, str, dict]:
    """An invented customer in one of the branch's areas: details, area, and its route."""
    route = branch["routes"][rng.randrange(len(branch["routes"]))]
    area = rng.choice(route["areas"])
    name = f"{rng.choice(FIRST + WOMEN)} {rng.choice(LAST)}"
    phone = f"{rng.choice(PREFIXES)} {rng.randrange(100000, 999999)}"
    building = rng.randrange(1, 60)
    details = {
        "customer_name": name,
        "customer_phone": phone,
        "address": f"{rng.choice(STREETS)}, building {building}, {area}",
        "order_price": str(rng.choice(COD_PRICES_USD)),
        "currency": "USD",
    }
    return details, area, route


def geography(company: dict) -> dict:
    """The company's areas, each on the route and branch that serves it."""
    areas = []
    for branch in company["branches"]:
        for route in branch["routes"]:
            for area in route["areas"]:
                slug = area.lower().replace(" ", "-")
                areas.append(
                    {
                        "reference": f"playground:area-{slug}",
                        "name": area,
                        "assignments": [{"branch_id": branch["id"], "route_id": route["id"]}],
                    }
                )
    return {
        "source_references": ["playground:public-place-names"],
        "scope_description": (
            "Pretend company for the hosted playground: public Lebanese place names on invented "
            "routes; not the company's coverage"
        ),
        "coverage_complete": False,
        "mapping_version": "playground-v1",
        "areas": areas,
    }
