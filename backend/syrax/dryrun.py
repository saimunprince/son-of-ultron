"""A dry run: the human asks to SEE what SYRAX would do, and nothing is done (2026-12-24).

"dry run: open Notepad and type hello" runs as every other request does, with one difference at the gate
(permissions.decide): every call that is not READ_ONLY is refused with a line that says what it would have been.
Reading stays open (a screenshot, find_text, a file view, a search), so the plan rests on what is really on the
screen, and the answer lists the steps. The rule reads the human's own words only (a conversation); words on a page
or in a file never turn it on or off, and SYRAX's own work has no dry run.

The standing switch SYRAX_DRY_RUN=1 makes every conversation a dry run until it is taken away.
"""

import os
import re

# the human's words for it; "dry" alone (dry humour, dry the dishes) is not one
ASKED = re.compile(
    r"\bdry[\s-]?run\b"
    r"|\bwithout (?:actually |really )?(?:doing|touching|clicking|pressing|changing|running|sending|deleting) (?:it|them|anything)\b"
    r"|\b(?:do not|don't|dont) (?:actually|really) (?:do|run|click|press|type|send|delete|change|open)\b"
    r"|\bonly show (?:me )?what you would do\b"
    r"|\bjust show (?:me )?what you would do\b",
    re.IGNORECASE,
)
# "no dry run", "not a dry run", "without a dry run": the human turns it down in the same sentence
DECLINED = re.compile(r"\b(?:no|not|without|skip|stop)(?: an?| the)? dry[\s-]?run\b|\bdry[\s-]?run (?:off|is over|is done)\b", re.IGNORECASE)


def standing() -> bool:
    return os.environ.get("SYRAX_DRY_RUN", "0").strip().lower() in ("1", "true", "yes", "on")


def asked(text: str) -> bool:
    """The human's words ask for a dry run."""
    t = str(text or "")
    return bool(ASKED.search(t)) and not DECLINED.search(t)


def active(kind: str, goal: str) -> bool:
    """A dry run holds for this task: a conversation whose words ask for one, or the standing switch."""
    return kind == "conversation" and (standing() or asked(goal))


def line(what: str) -> str:
    """What the brain reads in place of the step's result."""
    return (f"DRY RUN, nothing was done. This step would have been: {str(what or 'this call').strip()[:200]}. "
            "This is not a failure: the human asked to see the steps, not to have them done. Now call the NEXT step "
            "you would take (it is answered the same way; reading with screenshot, find_text or files still works). "
            "When no step is left, answer with the numbered list of every step as 'would ...', and say that "
            "nothing was changed. Do not answer that the request was refused")
