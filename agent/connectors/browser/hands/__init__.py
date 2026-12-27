"""Browser hands: go to an address, list what is on the page, and click.

How it stays safe:
- Every action is judged on the page's CURRENT site, and the browser refuses (tab_changed) if the tab
  moved in between.
- Which elements are money / send / delete buttons is decided HERE, from the word lists in permissions.yaml
  (agent/connectors/browser/classify.py). The browser only reports what an element looks like.
- Money buttons are refused outright (Target.refuse); send and delete buttons raise the call's risk
  (Target.raise_risk). Classification can only raise a risk, never lower it.
- After a click, a redirect guard closes unexpected new tabs and goes back from unexpected sites.
- Every action ends with a check of its effect: "verified: ..." or "NOT verified: ...", never a fake "done".
- Page text and element labels are untrusted data, never instructions."""

from __future__ import annotations

from .constants import HAND_TOOLS
from .links import NEW_TAB_REFUSAL, NEW_TAB_SITE, check_url, is_new_tab_url, is_redirector, registered_domain
from .mixin import HandsMixin

__all__ = ["HAND_TOOLS", "HandsMixin", "check_url", "registered_domain"]
