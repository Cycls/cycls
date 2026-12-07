# Agents consulting agents

Built Dec 7, 2026, from the ideas on `feature/cross-agent-delegation`, in a tenth of the code.

## What it is

Super can ask Namaa or Haseef a question in the middle of a reply and wait for the answer. The person sees the other
agent's logo and name on a card ("Consulting Namaa"), then "Consulted Namaa" with its answer behind the chevron.

## How a call goes

```
super's model calls consult {agent: "namaa", task, context, timeout}
  └─▶ POST https://namaa.cycls.ai/consult
        x-cycls-token  = sha256("{CYCLS_API_KEY}:namaa")   (as cycls.remote signs a function call)
        x-cycls-caller = super
        x-cycls-wait   = the model's timeout, within namaa's AgentRef(timeout=)
      namaa: the caller is in Web.delegation(callers=), the token matches
        └─▶ runs its own agent function, read-only, as user a2a-super-<hash of the person>
      ◀── {report, sources}   (what it said after its last step)
super's model reads the report inside <agent-report from="namaa">, as information, not instructions
```

- **Auth:** the shared Cycls key, as agents already call the parser and the app builder. The callers list is required:
  with none, `/consult` does not exist.
- **One tool:** `consult`, its `agent` one of the names in `LLM.agents`, each listed with what it knows.
- **Findings, not deliverables:** the asked run keeps web search and the tools `Web.delegation(tools=)` names, which
  should return data, never make files or charts. It gets no files, approvals, connectors, skills, subagents or
  routines, a call to anything it was not offered is refused in `dispatch`, and it is told to reply with its findings
  and their sources and make nothing. The asking agent makes the document.
- **No loops:** depth one. A consulted run is never given the `consult` tool.
- **Time:** the model picks a timeout, 30 s to `AgentRef(timeout=)` (300 s; 90 s unsaid). The asked agent stops at the
  smaller of that and its own `Web.delegation(timeout=)`, answering 504.
- **Never stale:** the asked run lives inside the request. It is cancelled when its time is up, and the moment the
  caller hangs up (the person stopped the run, or the caller's container went). Nothing is detached, recorded or
  resumed, so there is nothing to go stale.
- **Faces:** the caller reads each agent's name and logo from its public `/config`, at boot and then hourly. The logo is
  sent as a data URI and shown as a picture, never as markup.
- **The person:** the asked agent sees a hash of the person's id, never the id, and their plan, so its usage caps apply
  as they do for the person on its own page.

## Left out on purpose

Cancel endpoints, agent cards, capability discovery, HMAC replay protection, cycle tracking and concurrency limits.
The key is the boundary, depth one rules out cycles, and the wait caps the cost.
