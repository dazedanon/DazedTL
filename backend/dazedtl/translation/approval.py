"""What only the user decides, signed with this profile's own key, so a saved
file alone authorizes nothing: an API run's approval (jobs), and beside it
what DazedTL's own checks found, the launch check (launch_gate) and a runtime
hook's probes (hook_probes)."""

import hashlib
import hmac
import secrets
from pathlib import Path

from dazedtl.storage import write_bytes

from .files import digest


def _key(workspace):
    return Path(workspace) / "translation/approval.key"


def _signature(key, receipt):
    return hmac.new(
        key.read_bytes(), digest(receipt).encode("ascii"), hashlib.sha256
    ).hexdigest()


def sealed(workspace, receipt):
    """*receipt* with its signature, for `opened` to read back."""
    key = _key(workspace)
    if key.is_symlink():
        raise ValueError("The approval key must be a regular workspace file.")
    if not key.exists():
        write_bytes(key, secrets.token_bytes(32))
    return {**receipt, "signature": _signature(key, receipt)}


def opened(workspace, value):
    """The receipt this profile sealed, without its signature; None for
    anything else."""
    key = _key(workspace)
    if not isinstance(value, dict) or not key.is_file() or key.is_symlink():
        return None
    receipt = dict(value)
    signature = receipt.pop("signature", "")
    if not isinstance(signature, str) or not hmac.compare_digest(
        signature, _signature(key, receipt)
    ):
        return None
    return receipt
