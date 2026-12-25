#!/usr/bin/env python3
"""A stand-in for every AI service, on this computer only: it refuses what the real one would refuse.

    StandInService.py <accepted.json> <openrouter-models.json>

accepted.json says, for each service and model, which values each field of a request may hold.
Every request it gets goes to the output as one line of JSON."""
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ACCEPTED = json.load(open(sys.argv[1]))
OPENROUTER = json.load(open(sys.argv[2]))["data"]
PLAIN = {"model", "messages", "stream", "system", "max_tokens"}
CLAUDE_EFFORTS = ("low", "medium", "high", "xhigh", "max")
CLAUDE_THINKING = ("adaptive", "enabled", "disabled", "between_tools")
PORT = 9917


def flat(body):
    fields = {}
    for key, value in body.items():
        if isinstance(value, dict):
            fields.update({f"{key}.{inner}": deep for inner, deep in value.items()})
        elif key not in PLAIN:
            fields[key] = value
    return fields


def openrouter_rules(name):
    model = next(model for model in OPENROUTER if model["id"] == name)
    offered = set(model.get("supported_parameters") or [])
    rules = {"reasoning_effort": (model.get("reasoning") or {}).get("supported_efforts") or []}
    if "verbosity" in offered:
        rules["verbosity"] = ["low", "medium", "high", "xhigh", "max"]
    if "temperature" in offered:
        rules["temperature"] = True
    return rules


def refusal(service, body):
    model = body["model"]
    if service == "openrouter":
        rules = openrouter_rules(model)
    elif model in ACCEPTED[service]:
        rules = ACCEPTED[service][model]
    else:
        return f"unknown model {model}"
    fields = flat(body)
    for field, value in fields.items():
        allowed = rules.get(field)
        unsettled = rules.get("unclear", {}).get(field)
        if unsettled is not None and (not unsettled or value in unsettled):
            continue
        if field == "thinking.budget_tokens":
            if fields.get("thinking.type") != "enabled" or not 1024 <= value < body["max_tokens"]:
                return f"{field} {value}"
        elif not allowed or allowed is not True and value not in allowed:
            return f"{field} {value}"
    for clash in rules.get("never_together", []):
        if all(fields.get(field) in values for field, values in clash.items()):
            return "never together: " + ", ".join(f"{field} {fields[field]}" for field in clash)
    return None


def claude_model(name, rules):
    efforts, types = rules.get("output_config.effort", []), rules.get("thinking.type", [])
    supported = {effort: {"supported": effort in efforts} for effort in CLAUDE_EFFORTS}
    return {"type": "model", "id": name, "display_name": name, "max_tokens": 64000, "capabilities": {
        "effort": {"supported": bool(efforts), **supported},
        "thinking": {"supported": bool(types), "types": {kind: {"supported": kind in types} for kind in CLAUDE_THINKING}}}}


def model_list(service):
    if service == "openrouter":
        return {"data": OPENROUTER}
    if service == "claude":
        return {"data": [claude_model(*item) for item in ACCEPTED[service].items()], "has_more": False}
    return {"data": [{"id": name} for name in ACCEPTED[service]]}


def ollama_thinking(name):
    efforts = ACCEPTED["ollama"][name].get("reasoning_effort", [])
    if not efforts:
        return {"values": [False], "default": False}
    if set(efforts) == {"none", "high"}:
        return {"values": [True, False], "default": True}
    return {"values": efforts, "default": "medium" if "medium" in efforts else efforts[0]}


def reply(service, body):
    if service == "claude":
        speed = "standard" if body.get("speed") else None
        return [{"type": "message_start", "message": {"usage": {"speed": speed}}},
                {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Hello"}},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"}}, {"type": "message_stop"}]
    if service == "mistral" and body.get("reasoning_effort") not in (None, "none"):
        thought = {"type": "thinking", "thinking": [{"type": "text", "text": "Hm"}]}
        return [{"choices": [{"delta": {"content": [thought]}}]},
                {"choices": [{"delta": {"content": [{"type": "text", "text": "Hello"}]}, "finish_reason": "stop"}]}]
    return [{"choices": [{"delta": {"content": "Hello"}, "finish_reason": "stop"}]}]


class StandInService(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def answer(self, value, status=200):
        data = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        service, _, rest = self.path.strip("/").partition("/")
        rest = rest.split("?")[0]
        if rest.endswith("models"):
            return self.answer(model_list(service))
        if service == "llamacpp" and rest == "props":
            efforts = next(iter(ACCEPTED[service].values())).get("reasoning_effort", [])
            levels = [effort for effort in efforts if effort != "none"]
            return self.answer({"chat_template": "{% if enable_thinking %}" if "none" in efforts else "",
                                "chat_template_caps": {"reasoning_effort_levels": levels}})
        return self.answer({}, 200 if rest == "key" else 404)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        service = self.path.strip("/").split("/")[0]
        if self.path.endswith("/api/show"):
            return self.answer({"capabilities": ["completion"], "thinking": ollama_thinking(body["model"])})
        refused = refusal(service, body)
        print(json.dumps({"service": service, "model": body["model"], "refused": refused, **flat(body)}), flush=True)
        if refused:
            return self.answer({"error": {"message": refused}}, 400)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for event in reply(service, body):
            self.wfile.write(b"data: " + json.dumps(event).encode() + b"\n\n")
        return None


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", PORT), StandInService).serve_forever()
