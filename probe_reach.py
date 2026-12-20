import json
from storyline_capabilities.reach_client import search_via_reach
ENDPOINT = "http://127.0.0.1:8765/mcp"
QUERIES = [
"Travel guide for the Malacca Floating Mosque in Malaysia: opening hours, visiting notes, and the best spots for photos. This clip captures a cloudy-day visit to the white mosque by the sea. Sea views.",
"Malacca Floating Mosque",
"Masjid Selat Melaka travel guide",
]
for q in QUERIES:
    items, code, msg, diag = search_via_reach(
        query=q,
        sources=["web", "reddit", "youtube"],
        days=30,
        max_per_source=5,
        max_chars_per_item=500,
        endpoint=ENDPOINT,
        timeout_seconds=90,
    )
    print("=" * 60)
    print(q[:80])
    print("items:", len(items or []), "| code:", code, "| msg:", msg)
    print("source_summary:", diag.get("source_summary"))
    print("sources_used:", json.dumps(diag.get("sources_used"), ensure_ascii=False))
