"""RC33: change the Location of the operator's ChatGPT composer between two exact names (from RC28).

Usage: rc33_provision_location.py OPENAI_CONFIG OLD NEW. Needs mcp==1.30.0. Never types a message or sends.
"""

import asyncio
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adapters/openai"))

from fleet_openai import codex, config  # noqa: E402
from fleet_openai.protocol import Outcome, blocked, uncertain  # noqa: E402


async def select(page, old, new):
    cfg = page.cfg
    await page.open(codex.START)
    await page.sleep(4)
    s = await page.snapshot(codex.START)
    if not codex.signed_in(s, cfg["operator"]):
        raise blocked("account_mismatch")
    if codex.location(s, new):
        return "already"
    if not codex.location(s, old):
        raise blocked("location_unexpected")
    if 'button "Send" [disabled]' not in s:
        raise blocked("composer_busy")
    await page.call("browser_click", target=codex.ref(s, 'button "Location"'))
    await page.sleep(1)
    s = await page.snapshot(codex.START)
    option = 'option "(?:Cloud )?' + re.escape(new) + '"'
    if not re.search(option, s):
        await page.call("browser_type", target=codex.ref(s, 'combobox "Search locations"'), text=new)
        await page.sleep(3)
        s = await page.snapshot(codex.START)
    await page.call("browser_click", target=codex.ref(s, option))
    await page.sleep(3)
    s = await page.snapshot(codex.START)
    if not codex.signed_in(s, cfg["operator"]) or not codex.location(s, new):
        raise uncertain("location_unconfirmed")
    return "selected"


async def main(path, old, new, browser=codex.chrome):
    try:
        cfg = config.validate(json.loads(Path(path).read_bytes()))
        async with browser(cfg) as page:
            return {"status": "ok", "reason": await select(page, old, new)}
    except Outcome as out:
        return {"status": out.status, "reason": out.reason}
    except Exception:  # noqa: BLE001 - never print page text
        return {"status": "uncertain", "reason": "location_unconfirmed"}


if __name__ == "__main__":
    print(json.dumps(asyncio.run(main(*sys.argv[1:]))))
