---
name: persistent-service
description: Start a long-running server or daemon so it stays up after the
  agent turn ends and is reachable when a separate verifier or client connects
  later. Use for tasks that say a server must be "running", "listening", or
  reachable on a port at check time (gRPC/HTTP/socket servers, local package
  indexes, background daemons).
triggers:
- start the server
- run the server
- server must be running
- server listening
- keep the server running
- grpc server
- http server
- listen on port
- background service
- daemon
- local pypi server
- start a service
version: 1.0.0
schema_version: 2
skill_id: persistent-service
task_families:
- deployment
- backend-api
capabilities:
- api-design
- observability
aliases:
- keep-alive-server
- detached-daemon
- background-server
stack:
  languages:
  - python
  - bash
  frameworks: []
  independent: true
preconditions:
- a POSIX shell with setsid and nohup (standard on Linux task containers)
- the server binds a known host/port
required_tools: []
exclusions:
- one-shot scripts that exit after producing output (no server needed)
- Windows containers (setsid/nohup are POSIX; use a Windows service instead)
sections:
- id: why-servers-die
  heading: Why Servers Die
  stage: inspect
  requires_sections: []
- id: detach-correctly
  heading: Detach Correctly
  stage: implement
  requires_sections:
  - why-servers-die
- id: verify-it-stays-up
  heading: Verify It Stays Up
  stage: verify
  requires_sections:
  - detach-correctly
metadata_source: authored
---

# Keep a Server Running Past the Turn

When a task is graded by a separate step ("the gRPC server must be listening on
port N", "pip install from the local index"), the server has to outlive the
agent's own run. A server started as an ordinary background job dies the moment
the agent process exits — so the grader connects to a dead port and the task
fails even though the code was correct.

## Why Servers Die

A background job you launch is a child of the agent's process group. When the
agent run finishes, its process group is torn down (SIGKILL to the whole tree),
which kills the server with it. "I started it and verified it myself" is not
enough: it must survive your process exiting.

The fix is to fully detach the server into its **own session** so it is no
longer in the agent's process group and is not reaped on exit.

## Detach Correctly

On a Linux task container, launch the server like this (POSIX, proven to
survive the parent exiting):

```bash
setsid nohup <server-command> > /tmp/server.log 2>&1 < /dev/null &
```

- `setsid` puts the server in a new session and process group, so the agent's
  teardown cannot kill it.
- `nohup` detaches it from the controlling terminal (ignores SIGHUP).
- Redirect **all three** standard streams (`>`, `2>&1`, `< /dev/null`) so the
  server does not block on or hold the agent's pipes.
- The trailing `&` backgrounds it; wrapping the whole line in a subshell
  `( … & )` further disowns it from the current shell.

Python servers: prefer launching a module that binds and serves
(`setsid nohup python3 server.py …`), not an inline `-c` that the shell might
keep attached. Write the server's PID to a file if you need to manage it later.

Do **not** rely on `terminal(background=true)` alone for a server that must
survive verification — that is an ordinary tracked background job and is reaped
when the run ends. Use the detached form above for anything a later step
connects to.

## Verify It Stays Up

Prove persistence the way the grader will — in a *fresh* shell, after a moment:

```bash
sleep 1
# TCP port is accepting connections:
python3 - <<'PY'
import socket
s = socket.socket(); s.settimeout(2)
print("listening" if s.connect_ex(("127.0.0.1", PORT)) == 0 else "NOT listening")
PY
# or: curl -fsS http://127.0.0.1:PORT/health
```

If the check says not listening, read `/tmp/server.log` for the bind error
(port already in use, missing dependency, wrong host/interface — bind
`0.0.0.0`, not only `127.0.0.1`, if the grader connects from elsewhere). Fix,
relaunch detached, and re-check. Only report success once an independent
connection to the port succeeds.
