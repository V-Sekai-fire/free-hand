"""Background jobs: the model leaves a bash call running (background_after_s), goes on, and brings it back."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from fakes import FakeResponses, call, load_runtime, make_session, say, transcript

FREEHAND = "freehand"                       # the model's own words; a container runtime serves them with a shim
PACKAGED_FREEHAND = f"{sys.executable} -m freehand"


def outputs(h):
    return [i["output"] for i in transcript(h) if i.get("type") == "function_call_output"]


def request_text(request) -> str:
    return json.dumps(request["input"])


def test_a_call_left_running_becomes_a_job_and_a_note_says_when_it_finishes(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="sleep 0.5; echo from-the-job", background_after_s=0)],
                         [call("bash", 2, command="sleep 2")],
                         [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    first = outputs(h)[0]
    assert "[still running as job 1 after 0s" in first and "freehand jobs wait 1" in first
    assert "job 1 finished" not in request_text(srv.requests[1])      # still running when the call returned
    assert "[harness] job 1 finished: exit 0" in request_text(srv.requests[2])
    record = json.loads((h / "jobs" / "1.json").read_text())
    assert "from-the-job" in Path(record["output"]).read_text()


def test_the_model_brings_a_job_back_and_gets_its_output_and_exit_code(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="sleep 0.5; echo answer-42; exit 3", background_after_s=0)],
                         [call("bash", 2, command=f"{FREEHAND} jobs wait 1")],
                         [call("bash", 3, command="sleep 0.2")],
                         [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    waited = outputs(h)[1]
    assert "answer-42" in waited and "[job 1: exit 3]" in waited and waited.rstrip().endswith("[exit 3, " +
                                                                                              waited.rsplit("[exit 3, ", 1)[1].rstrip())
    assert all("job 1 finished" not in request_text(r) for r in srv.requests)   # waited on: no second report


def test_a_wait_can_itself_go_back_to_the_background(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="sleep 3; echo late", background_after_s=0)],
                         [call("bash", 2, command=f"{FREEHAND} jobs wait 1", background_after_s=1)],
                         [call("bash", 3, command=f"{FREEHAND} jobs list")],
                         [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert "[still running as job 2 after 1s" in outputs(h)[1]
    listing = outputs(h)[2]
    assert "1  running" in listing and "2  running" in listing


def test_a_command_that_ends_in_time_is_an_ordinary_result(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="echo quick; exit 4", background_after_s=30)], [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert "quick" in outputs(h)[0] and "[exit 4, " in outputs(h)[0]
    assert not (h / "jobs").exists()


def test_the_model_kills_a_job(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="sleep 30", background_after_s=0)],
                         [call("bash", 2, command=f"{PACKAGED_FREEHAND} jobs kill 1; {PACKAGED_FREEHAND} jobs list")],
                         [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert "[job 1: killed]" in outputs(h)[1] and "1  killed" in outputs(h)[1]
    pid = json.loads((h / "jobs" / "1.json").read_text())["pid"]
    time.sleep(0.2)
    assert not Path(f"/proc/{pid}").exists() or "Z" in Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1][:3]


def test_jobs_stop_when_the_session_process_exits(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="sleep 30", background_after_s=0)], [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url)
        agent = load_runtime(h).Agent(h)
        assert agent.run() == 0
    finally:
        srv.close()
    record = json.loads((h / "jobs" / "1.json").read_text())
    assert agent.jobs.status(record) == "running"
    agent.jobs.stop_all()                         # what the exit hook runs
    agent.jobs.wait(agent.jobs.get(1), timeout=5)
    assert agent.jobs.status(agent.jobs.get(1)) == "killed"


def test_a_bad_background_after_s_is_answered_and_nothing_runs(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="touch ran", background_after_s="soon")], [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert "background_after_s must be a number of seconds" in outputs(h)[0]
    assert not (tmp_path / "work" / "ran").exists()


def test_the_bash_tool_offers_background_after_s(tmp_path):
    srv = FakeResponses([[say("ok")]])
    try:
        h = make_session(tmp_path, srv.url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    bash = next(t for t in srv.requests[0]["tools"] if t["name"] == "bash")
    assert "background_after_s" in bash["parameters"]["properties"]
    assert "freehand jobs wait N" in bash["description"]


def test_a_container_runtime_serves_freehand_jobs_and_nothing_else(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="freehand jobs; freehand mcp list; echo rc=$?")], [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    out = outputs(h)[0]
    assert "No jobs in this session." in out
    assert "only `freehand jobs` is installed with this runtime" in out and "rc=127" in out
