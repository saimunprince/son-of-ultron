"""Live 2026-12-15: a stop during a quality run ended only the case in hand; the run went on (60 cases, every brain
out of quota) until a restart. A stop now ends the run: the journal says it was cancelled and nothing is scored."""

import time

from syrax.test_bridge import (  # noqa: F401
    ORIGIN, TestClient, boot, call, core_mod, drain_until_idle, recv_until, script, server,
)


def test_a_stop_ends_the_whole_quality_run(script):
    script.queue = [call("slow", {}, cid="call_slow")]
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
        ws.send_json({"type": "quality_run", "only": ["arith", "python", "file_create"]})
        recv_until(ws, "tool_start")
        ws.send_json({"type": "stop"})
        drain_until_idle(ws)
        time.sleep(0.5)
    j = core_mod.get_core().journal
    cancelled = j.events_of_type("quality.cancelled", limit=5)
    assert cancelled and cancelled[-1]["payload"]["pending"] == ["arith", "python", "file_create"]
    assert j.quality_runs(limit=5) == []
    assert len([t for t in j.tasks(limit=20) if t["kind"] == "eval"]) == 1  # no second case started
    assert not server.QUALITY_RUNS
