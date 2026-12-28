"""Short-lived transport worker. The parent enforces a deadline across DNS, TLS and HTTP."""
import http.client
import json
import os
from pathlib import Path
import re
import sys


def keys():
    raw = os.getenv("GEMINI_API_KEY", "")
    path = Path(__file__).with_name(".env")
    if not raw and path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            m = re.match(r"^\s*GEMINI_API_KEY\s*=\s*(.*)$", line)
            if m:
                raw = m[1]
                break
    values = [k.strip().strip("'\"") for k in raw.strip("[] ").split(",")]
    return list(dict.fromkeys(k for k in values if k))


def generate(model, api_key, payload, timeout=25, include_usage=False):
    connection = http.client.HTTPSConnection("generativelanguage.googleapis.com", timeout=timeout)
    try:
        connection.request("POST", f"/v1beta/models/{model}:generateContent",
                           json.dumps(payload).encode(), {"Content-Type": "application/json",
                                                          "x-goog-api-key": api_key})
        response = connection.getresponse()
        status = str(response.status)
        result = {"status": status}
        hint = response.getheader("Retry-After")
        if hint and hint.isdigit():
            result["retry_after"] = hint
        if status == "429":
            # Only retain the service's quota identifiers and retry hint.
            try:
                for detail in json.load(response).get("error", {}).get("details", []):
                    if "retryDelay" in detail:
                        result["retry_after"] = detail["retryDelay"]
                    for v in detail.get("violations", []):
                        result["quota"] = v.get("quotaId", "unknown")
                        result["limit"] = v.get("quotaValue")
            except (ValueError, AttributeError, TypeError):
                pass
        if status != "200":
            return result
        body = json.load(response)
        usage = body.get("usageMetadata", {})
        if include_usage:
            result["usage"] = usage
        result.update(tokens=usage.get("totalTokenCount"), input_tokens=usage.get("promptTokenCount"),
                      output_tokens=usage.get("candidatesTokenCount"))
        try:
            parts = body["candidates"][0]["content"]["parts"]
            result["answer"] = json.loads("".join(p.get("text", "") for p in parts if not p.get("thought")))
        except (IndexError, KeyError, TypeError, ValueError):
            result["status"] = "invalid_json"
        return result
    except (OSError, http.client.HTTPException, ValueError):
        return {"status": "connection_error"}
    finally:
        connection.close()


if __name__ == "__main__":
    print(json.dumps(generate(**json.load(sys.stdin))))
