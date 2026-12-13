"""Move cache directories left behind by older versions."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

_LOGGER = logging.getLogger(__name__)


def move_legacy_dir(old: Path, new: Path) -> None:
    """Move ``old`` to ``new`` unless ``new`` already exists; blocking.

    Both live under the config directory, so this is a single rename. Whatever
    cannot be moved is deleted: a cache can always be filled again.
    """
    if not old.is_dir():
        return
    if not new.exists():
        try:
            new.parent.mkdir(parents=True, exist_ok=True)
            old.rename(new)
            return
        except OSError as err:
            _LOGGER.warning("Could not move %s to %s (%s); deleting it", old, new, err)
    shutil.rmtree(old, ignore_errors=True)
