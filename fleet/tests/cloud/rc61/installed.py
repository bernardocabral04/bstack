"""Bind the one-turn launcher to an optional, preinstalled Codex executor."""
import os
import sys
from pathlib import Path

from window import av

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts/images"))
import with_availability as image  # noqa: E402


def selection(folder, cli, pins):
    """Absence selects the original launch. An incomplete image must never select it."""
    root = folder / "image"
    if not os.path.lexists(root):
        return None
    try:
        av.private(root)
        manifest, script = root / image.MANIFEST, root / image.SCRIPT
        raw, doc = av.private_json(manifest, "image_invalid")
        av.need(script.is_file(), "image_invalid")
        setup = av.private(script).read_bytes()
        av.need(doc["files"][image.SCRIPT]["sha256"] == image.sha(setup), "image_invalid")
        av.need(cli == {"path": image.build.DEST["openai"], "sha256": doc["fleetSha256"],
                        "profile": doc["profile"]}, "image_cli_mismatch")
        digest = image.checked_executor(doc, av.relay_operator.Operator(folder))
        pins.update({str(manifest): image.sha(raw), str(script): image.sha(setup)})
        return digest
    except image.Refused:
        raise av.Refused("image_executor_mismatch") from None
    except (OSError, KeyError, TypeError, ValueError):
        raise av.Refused("image_invalid") from None
