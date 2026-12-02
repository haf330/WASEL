"""The case agent's instructions: an always-on charter plus the guides code picks (step 4).

Owner, 2026-11-28: code loads the guide for the case's kind and recorded reason and the guide
for its current stage; the agent opens the few extras itself (`open_skill`). Guides describe
what tends to happen in words; September's numbers stay in code (`usual_times.json`).
"""

import hashlib
from functools import cache
from pathlib import Path

from wasel_core.coordination.investigation.triage import label

HERE = Path(__file__).parent / "instructions"
# Company reason labels as the system writes them, to their guide.
REASONS = {
    "No Answer لم يرد": "no_answer",
    "لم يرد اكثر من مرة": "no_answer",
    "Wrong Number رقم غلط": "wrong_number",
    "لا يريد الاستلام - Cancel By Customer": "refused",
    "Not Available غير موجود": "not_available",
    "Request Postpone طلب تأجيل": "postponed",
    "Numerous Postpone تأجيل أكثر من مرة": "postponed",
    "سيتم توصيله في المرة الثانية": "postponed",
    "postponed": "postponed",
    "Transfer تحويل لمنطقة اخرى": "transfer",
    "no reason": "long_wait",
    "late_limit": "long_wait",
    "no_action_limit": "long_wait",
    # Owner, 2026-12-02: the other labels in the September 2026 export (about 9% of delayed
    # orders) go to their closest guide instead of the general one.
    "Not Ordered مش طالب": "refused",
    "Wrong Item الطرد خطأ": "refused",
    "Duplicate مكرر": "refused",
    "URGENT/Wrong Price سعر خطأ": "refused",
    "يريد فتح الطرد / طلب فتح الطرد": "refused",
    "Specific Time طلب توصيل بوقت محدد": "postponed",
    "No Whatsapp - لا يوجد واتس اب": "no_answer",
    "Change Address تغيير عنوان": "address_and_pin",
}
# Reason guides kept with the extra guides the agent can also open itself (`open_skill`).
SKILL_GUIDES = {"address_and_pin"}
STAGES = ("finding_the_cause", "waiting_for_the_manager", "after_the_decision")


@cache
def _read(part: str) -> str:
    return (HERE / f"{part}.md").read_text(encoding="utf-8").strip()


def kind_of(case) -> str:
    return "cancellation" if str(case.trigger) == "rejected_cancellation" else "delay"


def reason_of(file) -> str:
    """The guide for the latest recorded reason; a case with none is a long wait."""
    reasons = [s.reason for s in file.steps if s.reason]
    if not reasons:
        return "long_wait"
    return REASONS.get(label(reasons[-1]) or "", "other")


def stage_of(file) -> str:
    plan = file.plans[-1] if file.plans else None
    if plan is None or plan.state == "declined":
        return "finding_the_cause"
    if plan.state in ("proposed", "out_of_date"):
        return "waiting_for_the_manager"
    return "after_the_decision"


def _reason_part(reason: str) -> str:
    return f"../skills/{reason}" if reason in SKILL_GUIDES else f"reasons/{reason}"


def instructions_for(case, file) -> str:
    """Charter, then this case's kind, reason and stage guides."""
    parts = (
        "charter",
        f"kinds/{kind_of(case)}",
        _reason_part(reason_of(file)),
        f"stages/{stage_of(file)}",
    )
    return "\n\n".join(_read(part) for part in parts)


@cache
def instructions_version() -> str:
    files = sorted(HERE.rglob("*.md")) + sorted((HERE.parent / "skills").glob("*.md"))
    digest = hashlib.sha256()
    for path in files:
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return "case-instructions:" + digest.hexdigest()[:12]
