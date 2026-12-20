import json
import sys
from storyline_capabilities.reach_client import search_via_reach

sys.stdout.reconfigure(errors="replace")

ENDPOINT = "http://127.0.0.1:8765/mcp"
LONG = "Travel guide for the Malacca Floating Mosque in Malaysia: opening hours, visiting notes, and the best spots for photos. This clip captures a cloudy-day visit to the white mosque by the sea. Sea views."
SHORT = "Malacca Floating Mosque"

for label, q in (("LONG", LONG), ("SHORT", SHORT)):
    for days in (30, 3650):
        items, code, msg, diag = search_via_reach(
            query=q,
            sources=["youtube"],
            days=days,
            max_per_source=5,
            max_chars_per_item=500,
            endpoint=ENDPOINT,
            timeout_seconds=90,
        )
        print("=" * 60)
        print(label, "days=", days, "| items:", len(items or []), "| code:", code, "| msg:", msg)
        print("sources_used:", json.dumps(diag.get("sources_used"), ensure_ascii=False))
        for it in (items or [])[:5]:
            print("  ", it.get("date"), (it.get("title") or "")[:60])
