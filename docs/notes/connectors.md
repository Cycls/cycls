# `cycls.connectors`

The shared connectors, used without their code. A private connector service holds the implementations; this
package is its client. The SDK keeps the sign-ins, the grants, the approvals, the tool policy and the audit log.

```python
from cycls import connectors

bundle = connectors.load_connectors(["jira", "notion"], settings=connectors.Settings(
    product="Acme",
    catalog="connectors.json",          # a recorded catalog; omit to fetch it at start
    read_only=("notion",),
))
web.connectors(*bundle.connectors)
llm.mcp(*bundle.mcp_servers)
if bundle.setup:                        # Zoho, Frappe HR, Odoo connect forms
    ...                                 # mount GET/POST /connectors/{name}/setup: bundle.setup.form and .submit
bundle.select_turn(context)             # once per turn
```

Record a catalog with `await connectors.fetch_catalog(product="Acme")` and review it like any dependency.

## Where a call goes

| Connector | Tools run | Sign-in rules run |
|---|---|---|
| Notion, Slack, HubSpot, monday, ClickUp, TikTok | the vendor's MCP server, from the agent | agent |
| Jira, Confluence, JSM, Trello, Asana, Buffer, Brevo | the service | agent |
| Zoho, Frappe HR | the service | service |
| Odoo | the service, to the person's own host | service |

## What the agent enforces

- Every write by a service-run or listed-tool connector needs the person's approval, under Auto too, and runs once
  per approval. An unknown outcome is never repeated. With Auto off a person sees the SDK's card and then this one.
- Listed connectors offer only listed tools. TikTok only tools the server marks read only.
- monday, ClickUp and TikTok are reached on their approved hosts only, at a public address, with no redirects.
- Declared connectors (Notion, Slack, HubSpot) use the SDK's own per-tool approvals.

## When the service is down

A recorded catalog still loads. Calls answer with an error; a write that may have reached the service is reported
as unconfirmed. Stored sign-ins are kept. Without a recorded catalog no connector is offered until a restart.

## Isolation

The service authenticates a token derived from `CYCLS_API_KEY`. It separates organisations, not the agents inside
one. The raw key and refresh tokens are never sent with a tool call.
