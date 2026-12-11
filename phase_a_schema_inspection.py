import json, hashlib
from pathlib import Path
from oauth_investigation_api.worker.guide_composition_models import guide_composer_json_schema
from oauth_investigation_api.worker.openai_structured_composer import build_openai_strict_schema

source = guide_composer_json_schema()
strict = build_openai_strict_schema(source)
Path("phase_a_actual_composer_source_schema.json").write_text(json.dumps(source, indent=2, ensure_ascii=False), encoding="utf-8")
Path("phase_a_actual_composer_provider_schema.json").write_text(json.dumps(strict, indent=2, ensure_ascii=False), encoding="utf-8")

def inspect(node, path="$", stats=None):
    if stats is None: stats = {"nodes": 0, "refs": [], "objects": [], "formats": [], "keywords": {}}
    if isinstance(node, dict):
        stats["nodes"] += 1
        for key, value in node.items():
            stats["keywords"][key] = stats["keywords"].get(key, 0) + 1
        if "$ref" in node: stats["refs"].append({"path": path, "ref": node["$ref"], "siblings": sorted(k for k in node if k != "$ref")})
        if node.get("type") == "object" or "properties" in node: stats["objects"].append({"path": path, "properties": len(node.get("properties", {})), "required": len(node.get("required", [])), "additionalProperties": node.get("additionalProperties")})
        if "format" in node: stats["formats"].append({"path": path, "format": node["format"]})
        for key, value in node.items(): inspect(value, path + "/" + key, stats)
    elif isinstance(node, list):
        for i, value in enumerate(node): inspect(value, path + "/" + str(i), stats)
    return stats

for name, schema in (("SOURCE", source), ("PROVIDER", strict)):
    data = json.dumps(schema, separators=(",", ":"), ensure_ascii=False).encode()
    s = inspect(schema)
    print("\\n" + name + " SCHEMA")
    print("BYTES:", len(data), "SHA256:", hashlib.sha256(data).hexdigest())
    print("NODES:", s["nodes"], "REFS:", len(s["refs"]), "OBJECTS:", len(s["objects"]))
    print("DEFINITIONS:", len(schema.get("$defs", {})))
    print("FORMATS:", s["formats"])
    print("REF SIBLINGS:", [x for x in s["refs"] if x["siblings"]])
    print("OBJECTS NOT STRICT:", [x for x in s["objects"] if x["additionalProperties"] is not False or x["properties"] != x["required"]])
    print("KEYWORDS:", json.dumps(s["keywords"], sort_keys=True))
print("\\nEXPORTED: phase_a_actual_composer_source_schema.json")
print("EXPORTED: phase_a_actual_composer_provider_schema.json")
