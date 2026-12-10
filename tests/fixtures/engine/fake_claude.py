"""stands in for claude -p --input-format stream-json: echoes each user turn, ends on 'finish'"""

import json
import sys
import time

print(json.dumps({"type": "system", "subtype": "init", "session_id": "s-1"}), flush=True)
if "--auth401" in sys.argv:
    # a dead credential: claude keeps retrying and never reaches a result on its own
    for attempt in range(1, 600):
        retry = {"type": "system", "subtype": "api_retry", "attempt": attempt, "error_status": 401}
        print(json.dumps(retry), flush=True)
        time.sleep(0.1)
for line in sys.stdin:
    text = json.loads(line)["message"]["content"]
    block = {"type": "text", "text": f"heard: {text}"}
    print(json.dumps({"type": "assistant", "message": {"content": [block]}}), flush=True)
    if text == "finish":
        fail = "--fail" in sys.argv
        result = {
            "type": "result",
            "subtype": "success",
            "is_error": fail,
            "result": "ok",
            "session_id": "s-1",
            "total_cost_usd": 0.01,
        }
        print(json.dumps(result), flush=True)
        break
