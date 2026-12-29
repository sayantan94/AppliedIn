"""A stand-in ACP agent for tests: speaks the protocol over stdio, offline.

It answers each prompt with a reply chosen from the prompt's text, asks once
for a tool permission (which the client must refuse), and records what it saw
in the file named by FAKE_ACP_LOG so a test can check it.
"""

import json
import os
import sys

LOG = os.environ.get("FAKE_ACP_LOG", "")
sessions = 0
closed = []


def send(msg):
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


def record(**kw):
    if LOG:
        with open(LOG, "a") as fh:
            fh.write(json.dumps(kw) + "\n")


def read():
    line = sys.stdin.readline()
    return json.loads(line) if line else None


record(env=sorted(os.environ), cwd=os.getcwd())
while (msg := read()) is not None:
    method, rid = msg.get("method"), msg.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": 1, "agentCapabilities": {
            "loadSession": True, "sessionCapabilities": {"resume": {}}}}})
    elif method == "session/resume":
        record(resumed=msg["params"]["sessionId"])
        send({"jsonrpc": "2.0", "id": rid, "result": {}})
    elif method == "session/new":
        if os.environ.get("FAKE_ACP_SIGNED_OUT"):
            send({"jsonrpc": "2.0", "id": rid,
                  "error": {"code": -32000, "message": "Authentication required"}})
            continue
        sessions += 1
        record(new=f"s{sessions}")
        send({"jsonrpc": "2.0", "id": rid, "result": {"sessionId": f"s{sessions}"}})
    elif method == "session/prompt":
        sid = msg["params"]["sessionId"]
        text = msg["params"]["prompt"][0]["text"]
        # Ask to use a tool; the client must refuse.
        send({"jsonrpc": "2.0", "id": 9000 + sessions, "method": "session/request_permission",
              "params": {"sessionId": sid, "toolCall": {"title": "cat /etc/hosts"},
                         "options": [{"optionId": "yes", "kind": "allow_once", "name": "Allow"},
                                     {"optionId": "no", "kind": "reject_once", "name": "Reject"}]}})
        answer = read()
        record(permission=answer.get("result"))
        reply = "plain answer"
        if "FUNCTIONS YOU MAY CALL" in text:
            reply = '{"tool_calls": [{"name": "save", "arguments": {"x": 1}}]}'
        elif "ANSWER FORMAT" in text:
            reply = 'Sure: {"ok": true}'
        for piece in (reply[: len(reply) // 2], reply[len(reply) // 2:]):
            send({"jsonrpc": "2.0", "method": "session/update", "params": {
                "sessionId": sid, "update": {"sessionUpdate": "agent_message_chunk",
                                             "content": {"type": "text", "text": piece}}}})
        record(session=sid, prompt=text)
        send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
    elif method == "session/close":
        record(closed=msg["params"]["sessionId"])
        send({"jsonrpc": "2.0", "id": rid, "result": {}})
    elif rid is not None:
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "nope"}})
