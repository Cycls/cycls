# Delegation: an agent asks another, independently deployed agent for part of its work

**Status**: proposed implementation on branch `feature/cross-agent-delegation`, for review. Explicitly registered
agents, read-only tasks, a shared-secret identity that a platform identity replaces. It is an MVP, not
production-ready (see "What is not done"), and it is not an implementation of the A2A protocol.

Cycls agents are separate deployments, each good at one thing. Today the only ways for one to use
another are a plain HTTP tool the developer writes by hand, or an MCP connector, and neither carries who is asking,
how deep the chain is, how long it may take, or that the answer is data. `cycls.Subagent` is not it either: a subagent
is a child of one run, in the same deployment, sharing its workspace.

Delegation gives the caller one more tool per registered agent. The caller keeps the conversation and writes the
final answer; the specialist runs the task through **its own** agent runtime, **read-only**, in an account of its own,
and returns a report, citations and metadata. The report reaches the caller's model as **untrusted data**.

```python
# the caller
llm = cycls.LLM().model(...).agents(
    cycls.AgentRef("legal", "https://legal.example.com", "advertising law and compliance",
                   auth=cycls.HMACAuth("support", secret=cycls.env("LEGAL_DELEGATION_SECRET"))),
    max_depth=2, max_calls=4)

# the specialist: one line on its Web, and the custom tools a delegated run may use
llm = cycls.LLM().model(...).tools([...]).on("lookup_regulation", ...).delegable("lookup_regulation")
@cycls.agent(web=cycls.Web().delegation(cycls.HMACAuth(secrets={"support": cycls.env("SUPPORT_DELEGATION_SECRET")})), ...)
```

## Decisions

| | Decided |
| --- | --- |
| Who is called | Only agents registered with `AgentRef`, at their registered address. The model picks a tool and writes a task; it never supplies a URL |
| How the model sees it | One tool per agent, `ask_<name>`, with `task` and an optional `context`. The description says to pass only what is needed |
| What the specialist runs | The agent's own function, with a `Context` carrying `context.delegation`; no new code path to write |
| What it may do | **Read only.** Of the builtins only `WebSearch`; of its custom tools only those named in `LLM.delegable(...)`; no connectors, approvals, skills (`skill` can publish), helpers (`Agent`, `Ask`), Bash, Editor, Canvas. A tool the run was not offered is **refused at dispatch**, not only hidden from the model |
| Whose account it runs in | `a2a-<caller>-<user ref>`: one per calling agent and end user; never the end user's own workspace, never a team's |
| What identifies the end user | An opaque reference (`sha256` of caller, kind and id, 20 hex), the same person the same ref, no id, org or credential |
| What comes back | `{status, result, citations, metadata}`; the model reads it fenced as `<delegation-result>` with a notice that it is data |
| Wire | `POST /a2a/tasks` (JSON, one reply) and `GET /.well-known/agent-card.json`. A2A's concepts, not its JSON-RPC envelope (below) |
| Identity | `DelegationAuth`, replaceable; `HMACAuth` is the local implementation (signed, audience-bound, request-bound, single-use token) |
| New dependencies | None. `httpx`, `fastapi` are already in every agent's image |
| Existing features | Untouched: `Subagent`, `MCP`, connectors, `.on` tools. An LLM with no `.agents` and a Web with no `.delegation` behave exactly as before |

## Public API

```python
cycls.AgentRef(name, url, description, *, auth, audience=None, timeout=120, insecure=False)
cycls.LLM().agents(*refs, max_depth=2, max_calls=4)     # the caller's side
cycls.LLM().delegable(*custom_tool_names)               # the specialist's side: what a delegated run may use
cycls.Web().delegation(auth, *, about=None, max_depth=2, timeout=300, concurrent=4)
cycls.HMACAuth(caller=None, *, secret=None, secrets=None, ttl=60)
cycls.DelegationAuth                                      # subclass for a platform identity: sign(), verify()
```

`AgentRef` refuses, at construction: a name that is not a tool name, an empty description, **no `auth`**, an address
that is not http(s), carries credentials, a query or a fragment, and plain `http` anywhere but loopback unless
`insecure=True` (a local container). The path of the address is kept, so one host can serve several agents.

## The wire

```
POST {url}/a2a/tasks
Authorization: Bearer v1.<payload>.<mac>          x-cycls-trace: <trace id>
{"task": "...", "context": "..."}                 (each at most 8,000 characters; the body at most 64 KB)

200 {"status": "completed", "result": "...", "citations": [{title, url, snippet}],
     "metadata": {"trace_id", "agent", "duration_ms", "steps", "tools"}}
200 {"status": "failed", "error": {"code": "agent_error", "message": "..."}}
401 unauthorized · 400/413 rejected · 403 depth | cycle · 429 busy · 504 timeout   (each {"status": "failed", "error": {"code"}})

GET {url}/.well-known/agent-card.json   → name, description, url, endpoint, authentication.scheme, capabilities, skills
```

The token's claims: `iss` (the caller), `aud` (the one agent it is for), `iat`/`exp` (60 s), `jti` (single use),
`bh` (sha256 of the body), `tr` (trace id), `d` (depth), `p` (path: the agents the request has passed through),
`u`/`o` (opaque user and organisation references), `b` (seconds the caller will wait).

### Why not A2A's wire, and what was taken from it

A2A (the Agent2Agent protocol) is JSON-RPC 2.0 over HTTP with task lifecycles, streaming, push notifications and
agent cards. Adopting it whole means its SDK or a few hundred lines of envelope for a lifecycle the MVP does not
need: one read-only task, one reply. What is kept is what carries over: the **agent card** at the well-known path,
the **task states** (`completed`, `failed`), **parts** as text, and **artifacts** as `citations`. The delegation
layer is isolated in `cycls/_agent/delegation.py`, so an A2A transport (`message/send`, `tasks/get`, SSE) can be
added beside `/a2a/tasks` without touching the loop or the tools, when a partner outside Cycls needs it.

## Explicit cancellation (2026-12-01, after the first deployed trial)

A hang-up is not enough: on Cloud Run a client that disconnects does **not** stop the specialist (measured: a 4 s hang-up
and a Stop in the caller's chat both left the task running to its full budget). So the caller now says so:

```
POST {url}/a2a/tasks/cancel      Authorization: Bearer v1....      {"task_id": "<this call's own id>"}
200 {"status": "cancelling" | "not_running", "stopped": n}          401 unsigned, wrong caller or id mismatch
```

- Every call carries its **own task id** (`ti`, a signed claim; 16 hex), distinct from the conversation's trace id. A cancel
  names that id, so cancelling one call can never touch, or leave a tombstone against, another call of the same conversation.
- Signed like a task (audience-bound, body-bound, single-use); the token's `iss` must be the caller whose task it is, and its
  `ti` must equal the body's `task_id`. A caller can only stop **its own** tasks.
- The caller sends it when its tool call is cancelled (Stop), best effort, 5 s, never raising; the hang-up still happens too.
- **Races.** Cancel before the task arrives: a 120 s tombstone on that one task id refuses it (499) once. Cancel after the task
  finished: `not_running`. Cancel during the run: the handler stops waiting, cancels the run, and answers 499 `cancelled`.
  The specialist's `delegation_served` line carries `task_id` and `status=cancelled`, which is how termination is verified.
- **Multi-instance.** The registry is per process. Behind several instances a cancel can reach one that does not have the
  task (`not_running`); the task then ends at its budget (`b`, at most the caller's timeout). Cloud Run session affinity or
  a shared store (limitation 2) closes this.
- A failed delegation also shows the person a warning callout ("... could not be consulted ... not verified by it"), whatever
  the model writes.

## What happens

1. The caller's model calls `ask_legal({task, context})`.
2. The handler refuses before anything leaves: no task, a task or context over the cap, a **cycle** (the agent is
   already in the chain), **depth** beyond `max_depth`, `max_calls` spent, no time left in an inherited budget.
3. It signs a token over the exact body and posts it, with no redirects, within the smaller of the ref's `timeout` and
   what remains of the chain's budget.
4. The specialist verifies the token (caller known, audience is itself, unexpired, body unchanged, not seen before),
   validates the shape of the request and of every claim, repeats the depth and cycle checks, takes a place in its
   concurrency limit, and runs its function with a framed task: delegated, not from a person, read only.
5. It waits for the run, the budget, or the caller hanging up, whichever is first; the last two cancel the run.
6. The caller reads the reply (size-capped, shape-checked, citations filtered to http(s), metadata to a known set),
   fences it, defangs any copy of its own tags, and hands the model the result and a notice. Citations are also
   shown to the person as sources.

Every failure (unauthorized, busy, depth, cycle, budget, timeout, unavailable, malformed, rejected, agent_error) is a
`<delegation-result status="failed" code="...">` the model can read and explain. None of them is an exception that
breaks the person's chat.

## Security controls

| Concern | Control | Tested |
| --- | --- | --- |
| Calling anything unregistered | Only `AgentRef`s; the model never supplies a URL; redirects not followed; the allowlist is the registration; link-local, unspecified and multicast addresses (cloud metadata) are refused even with `insecure=True` | `test_an_address_that…`, `…link_local…`, `…redirect…` |
| Trusting every `*.cycls.ai` | Nothing is trusted by domain. A caller is trusted by its secret, per caller; a specialist by the `secrets` map | `test_nothing_runs_for_an_unsigned…` |
| Anonymous or replayed requests | Token: signed, audience-bound, body-bound, 60 s (and **no more than 300 s whatever its signer wrote**), single-use; one answer (401) for every reason, including a verifier that fails in its own way | `test_a_token_is_good_once…`, `…longer_than_the_allowed_lifetime…`, `…fails_in_its_own_way…` |
| Raw credentials forwarded | Never. The end user is an opaque reference; no cookies, no JWT, no connector tokens | `test_what_leaves_is_the_task…` |
| User, org and workspace isolation | The specialist runs in `a2a-<caller>-<user ref>`: its own files, memory, chats. A caller with no signed-in user is kept apart **per conversation**, never pooled into one account | `test_the_task_runs_in_an_account…`, `test_two_end_users…`, `…without_an_account…` |
| Minimal context | The caller sends `task` and a `context` the model chose, each capped; no history, files, identity | `test_what_leaves…` |
| Writes and external actions | A delegated run is read-only (above); no approvals, connectors, skills or helpers; **`dispatch` refuses any tool name the run was not offered** (`ToolContext.only`), so a model that names `bash` anyway still cannot run it | `test_a_delegated_run_keeps_only…`, `…cannot_run_a_tool_it_was_never_offered` |
| Prompt injection from the reply | Fenced; **everything** from the reply (text, citation titles, metadata names) has the fence's tags defanged in any spelling; nothing from the reply goes in the opening tag (`code` is `[a-z_]` or dropped); a notice after it, a system line and tool description saying it is data | `test_the_reply_comes_back_fenced…`, `…nothing_the_specialist_sends_can_close_the_fence…`, `…cannot_steer_the_caller` |
| Prompt injection from the task | Framed as not from a person, from an authenticated caller, read-only: the worst it can do is waste a read | `test_…framed_as_not_the_persons` |
| Runaway chains | `max_depth` on both sides, a path of every agent passed through (cycle), a trace id | `test_depth_and_cycles…`, `…asks_back…` |
| Runaway cost and time | `max_calls` per answer, a per-call timeout, a budget that shrinks along a chain, a cap on the specialist's own time, a concurrency limit taken at once (429, never queued) | `test_a_task_that_outlives…`, `…beyond_the_concurrency_limit…` |
| Cancellation | Stop on the caller's run cancels the tool call, which closes the connection, which stops the specialist's run (a `receive()` watcher, since `is_disconnected` is blind behind the server's middleware) | `test_stopping_the_callers_run_stops_the_specialists_work`, `test_cancelling_the_caller…` |
| Hostile or broken responses | Size cap while streaming (on both sides), shape and type checks, no HTML, no redirects; a run that fails part way is a failure, never a short success | the parametrized failure test, `…fails_part_way…` |
| Observability | `delegation` / `delegation_served` log lines on both sides with trace, depth, agent, caller, status, ms; the trace id travels in the token and the reply | |
| Secrets in the image | `HMACAuth` takes `cycls.env(NAME)`, read when used, so it is not pickled into the deployed function | `test_a_secret_can_come_from_the_environment…` |

## Adversarial review (2026-12-01)

A second pass attacked the first version instead of trusting its tests. Found, fixed, and now held by a test that
failed before the fix:

| Found | Fix |
| --- | --- |
| **Read-only was not enforced.** `dispatch` ran any tool name the harness knows, offered or not | `ToolContext.only`: a delegated run runs only what it was offered |
| `skill` (which can **publish**) was always added | A delegated run has no skills |
| A reply could close its own fence: `code="…"`, citation titles and metadata tool names were not defanged | The whole body is defanged; `code` and tool names are plain words or dropped |
| Anonymous end users all shared one specialist account | Kept apart per conversation |
| A token's lifetime was whatever its signer wrote (and the replay memory grew with it) | At most 300 s |
| A failing custom verifier was a 500 | A 401 |
| The concurrency check could queue instead of refuse | The slot is taken before anything awaits |
| A run that raised after printing half a report was a "completed" short report | A failure |
| `insecure=True` could register the cloud metadata address | Link-local, unspecified and multicast addresses are refused |
| The card echoed `Host` / `X-Forwarded-Host` | It echoes nothing |
| A second `.agents(...)` silently reset the limits; `ask_<name>` could silently replace a developer's own tool | Limits kept; a clash is an error, in either order |
| Every call rebuilt a TLS context: **27.5 ms per hop instead of 4.2 ms**, serialising concurrent calls | One shared context |

Held up under attack: replay and cross-audience / cross-body reuse, redirects not followed, SSRF through the model
(it never supplies a URL), cancellation through the real Stop path, the depth and cycle checks on both sides.

## What is not done (production requirements)

These need the platform, or a decision, and are not faked here:

1. **A platform identity for agents.** `HMACAuth` shares a secret per pair. Production wants Cycls to issue a signed
   token (like Clerk's, verified against a JWKS) naming the calling agent, its owner, the audience, and the opaque
   user and organisation references, so no secret is shared and a revoked agent stops working everywhere. Implement
   `DelegationAuth.sign/verify` for it; nothing else changes.
2. **A replay store shared across instances.** The single-use memory is per process; behind several Cloud Run
   instances a token is bounded by its 60 s life and its body hash alone. Use the platform's store.
3. **Entitlements.** Which agents may call which, per organisation, and what a delegated call costs and to whom.
   Today the specialist's cost is not reported back (`metadata` has duration and steps), and a delegated run has no
   plan, so a specialist that gates features on the person's plan sees an account with none.
4. **Consent and disclosure** for sharing a person's context with another agent (a line in the chat, an
   organisation setting). The tool step shows `ask_legal(task)` and the specialist's sources; nothing more.
5. **A registry** for discovery. The MVP registers agents by hand, by design; the card is there for a registry to read.
6. **Audit rows** in each workspace's audit log (docs/rfc-file-metadata.md). Delegations are structured log lines now.
7. **Long and streaming tasks.** One reply within the timeout. A2A's `tasks/get` and SSE are the path, and the
   background-agent card (docs/rfc-subagents.md) is the UI for it.
8. **Cleaning up** the delegated accounts a specialist's volume keeps (`a2a-*` folders).

Other limits to know:

- A specialist whose function does not go through `LLM.run` (a hand-written loop with `.loop(fn)` is fine: it is
  given the restricted arguments; a function that never calls the LLM at all) is restricted only by what it does.
- `WebSearch` is allowed in a delegated run, so words from the caller's task can reach the search backend. Take it
  out of the specialist's `allowed_tools` if that matters.
- A tool named in `LLM.delegable(...)` is the developer's declaration that it is safe to run for another agent. The
  SDK cannot check that it reads only.
- The caller's `depth` and `path` claims are signed but written by the caller: a caller that lies about them is
  stopped only by the specialist's own `max_depth` and by its own path check, not by the chain's honesty.
- The deterministic tests use scripted models and local processes. `tests/agent/scenarios/test_delegation_live.py --live`
  runs a real model on both sides (autonomous choice to delegate or not, minimal context, injection through the reply,
  latency and cost) and needs `ANTHROPIC_API_KEY`.

## Second iteration: capabilities, result checks, parallel calls

Opt-in and additive; a caller or specialist that sets none of it behaves as before.

- **Capabilities.** `AgentRef(..., capabilities=["advertising law", "labelling"])` adds `Expertise: ...` to the tool's
  description, so the model chooses from stated expertise with no extra model call. `Web.delegation(..., capabilities=[...])`
  publishes the same labels in the card (`capabilities.expertise`, and one entry per label in `skills`). Up to 12 labels,
  letters, digits, spaces and `- _ . /`.
- **Result checks.** A completed reply carries `(structure checks, not a fact check: ...)` inside the fence. Deterministic
  only: an empty report, a report cut at the size cap, citations dropped for not being http(s), and words the caller
  asked for in the optional `expect` argument (at most 10, 80 characters each) that the report lacks. A report that
  passes is executed and well-formed, **not** verified true. A flagged report is still handed over whole, and the issue
  count is logged as `delegation_checks`. The Consulting / Consulted UI is unchanged.
- **Parallel calls.** Already provided by the harness, which runs every tool call of a turn at once. Held by tests: two
  specialists in about one specialist's time, each reply attributed to its agent, one failure leaving the others, one
  `max_calls` budget across simultaneous calls, and Stop sending a cancel for every call in flight. No caller-side
  concurrency limit was added: `max_calls` bounds it.
- **Cost.** Not reported. The reply's `metadata` has duration and steps only, and no figure is invented; per-call cost
  needs the platform (below).

### Measurements

Deterministic (`tests/agent/delegation_v2_test.py`): precision/recall arithmetic over scripted decisions, parallel
execution, failure isolation, repeated-run identity of the checked result, and delegation overhead against the bare call.
Needs a real model (`tests/agent/scenarios/test_delegation_live.py --live`): whether the model delegates when it should
and not when it should not (precision and recall), whether it uses the answer, the delegation rate over repeated runs,
latency and cost per scenario. Uplift against independent execution is not measured here.

## Deferred proposals (need maintainers or the platform)

1. **Artifact sharing.** Not built. Proposal: a specialist returns file *handles*, never paths: `{id, name, mime, size,
   sha256, expires}` signed with the delegation auth, bound to the caller, the end user's opaque reference and the trace.
   Files are written by the specialist into its own `a2a-<caller>-<user>` account on the existing volume and fetched
   by the caller once through a signed `GET /a2a/files/<id>`, never browsed. The caller validates type by content
   (not extension) against an allowlist (pdf, png, jpeg, csv, json, docx, xlsx, pptx), enforces a size cap, copies the file
   into the *caller's* workspace as its own, and drops the handle at expiry. A delegated run stays read-only: producing
   a file needs a decision on whether writing to its own account counts. Needs SDK maintainer alignment on storage.
2. **CMS discovery.** Today the CMS supplies a name and logo through `/config` (`pass_metadata`). Proposal: the same
   record gains `delegation: {endpoint, protocol, capabilities, available}` and an org-level list of agents allowed to call
   each other; `AgentRef` would read it as it reads the brand. Requires CMS schema and entitlement decisions.
3. **Platform identity, shared replay store, distributed cancellation, billing and cost attribution, consent
   management, standard A2A transport, streaming and resumable tasks.** As in "What is not done" above; none is addressed
   here because each changes shared infrastructure.

## Files

`cycls/_agent/delegation.py` (all of it: refs, auth, caller, server), `LLM.agents` / `LLM.delegable` and the
delegated-run restriction in `cycls/_agent/harness/llm.py`, `ToolContext.only` and its refusal in
`cycls/_agent/tools/__init__.py`, and its setting in `cycls/_agent/harness/main.py`, `Web.delegation` in `cycls/_agent/web/builder.py`, the
two routes and `Context.delegation` in `cycls/_agent/web/server.py`, the wiring in `cycls/_agent/main.py`, the
exports in `cycls/__init__.py` and `cycls/_agent/__init__.py`. Tests: `tests/agent/delegation_test.py` with the two
agents it runs as processes in `tests/agent/delegation_agents.py`; the live tier in
`tests/agent/scenarios/test_delegation_live.py`. Examples: `examples/delegation/`.
