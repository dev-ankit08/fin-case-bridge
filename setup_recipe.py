"""Create (or update) the case-management recipe in MeshMesh from recipe.md. Run once, and again after editing recipe.md.
Needs the one-time MeshMesh sign-in (http://localhost:<PORT>/oauth/start with the bridge running)."""
import json

import config, meshmesh

text = (config.ROOT / "recipe.md").read_text(encoding="utf-8")
saved = config.DATA / "recipe.json"
if saved.exists():
    ref_id = json.loads(saved.read_text())["id"]
    meshmesh.call_tool("reference_write_files", {"id": ref_id, "writes": [{"path": "recipe.md", "content": text}]})
    print("Recipe updated:", ref_id)
else:
    ref = meshmesh.call_tool("reference_create", {
        "name": "Manage a Salesforce Case (comment, close, update)", "kind": "recipe",
        "description": "Add a comment to, close, or update one Salesforce Case, then verify it.",
        "files": [{"path": "recipe.md", "content": text}]})
    ref_id = ref.get("id") or ref.get("reference", {}).get("id")
    saved.write_text(json.dumps({"id": ref_id}))
    print("Recipe created:", ref_id)
