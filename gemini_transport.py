"""Short-lived transport worker. The parent enforces a deadline across DNS, TLS and HTTP."""
import http.client
import json
import sys


def generate(model, api_key, payload):
    connection = http.client.HTTPSConnection("generativelanguage.googleapis.com", timeout=25)
    try:
        connection.request("POST", f"/v1beta/models/{model}:generateContent",
                           json.dumps(payload).encode(), {"Content-Type": "application/json",
                                                          "x-goog-api-key": api_key})
        response = connection.getresponse()
        status = str(response.status)
        result = {"status": status}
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
