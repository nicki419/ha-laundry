"""Classify statement lines before they become personal laundry runs."""

import re
from decimal import Decimal

from ..provider.base import MachineKind

# Match complete appliance labels, not account entries such as "Vask saldo".
_MACHINE_LABELS = (
    (r"vask(?:emaskine)?|washer|wash(?:ing machine)?|tvätt(?:maskin)?", MachineKind.WASHER),
    (r"t[øo]r(?:retumbler)?|dryer|tork(?:tumlare)?", MachineKind.DRYER),
    (r"t[øo]rreskab|drying cabinet|torkskåp", MachineKind.DRYING_CABINET),
    (r"mangel|ironer|rulle", MachineKind.IRONER),
)


def run_charge_kind(
    label: str,
    amount: Decimal | None,
    *,
    returned: bool = False,
    machine_kind: MachineKind | None = None,
) -> MachineKind | None:
    """Return the appliance kind for a run, or None for an adjustment."""
    if returned or (amount is not None and amount < 0):
        return None
    if machine_kind is not None:
        return machine_kind  # Exact match to a provider's machine catalog.
    for names, kind in _MACHINE_LABELS:
        if re.fullmatch(rf"(?:{names})(?:\s*\d+)?", label, flags=re.IGNORECASE):
            return kind
    return None
