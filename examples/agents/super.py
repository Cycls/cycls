# uv run cycls run examples/agents/super.py
# uv run cycls deploy examples/agents/super.py
# cd client && npm run dev
# uv run pytest tests/agent/ -v

from datetime import datetime, timezone

import os

import cycls
from catalog import ALL, APIS, SERVERS, posthog_mcp

FREE_MONTHLY_LIMIT = 5
EXEMPT_USERS = {
    "user_2yY1NGlkgUtCgYiPLSHQUriCWrr",
    "user_2yXuICg28R0J2xXMDb6csQ0iEu9",
    "user_32PvPiUrZ649nniAJrLjzGSTRnS",
    "user_36FACLzxj35TJLMiYhGGj30k3bt",
    "user_3C4OrVnUh3PbayK89C73tqYPzOD",
}

# .pip("pandas")/.apt("ffmpeg")/.run("...") add deps + build steps; .volume("/data")
# moves the workspace mount; .rebuild() forces a no-cache build.
image = cycls.Image().copy(".providers.env", ".env")#.rebuild()

# The connectors. Every declaration — endpoints, scopes, what a key looks like, which grant is
# shareable — is `catalog.py` beside this file: OAuth apps registered by hand,
# servers that register themselves, a pasted key and a pasted address.

# What cannot live in catalog.py is code. cloudpickle pickles a function defined in the file you deploy
# (`__main__`) by value and one defined in an imported module by reference, so a classifier or a tool
# handler declared there would boot the container into `import catalog` and die. Hence this one here:
# PostHog is a single `exec` tool taking CLI-style commands, so *Ask* would stop on every question —
# this says which command actually changes something, and reads pass straight through.
def posthog_writes(tool, args):
    import json, re
    return bool(re.search(r"\b(create|update|delete|patch|archive|set)\b", json.dumps(args).lower()))


posthog_server = posthog_mcp.writes(posthog_writes)

web = (
    cycls.Web()
    .auth(cycls.Clerk())
    .connectors(*ALL)  # the directory; each is served at /connectors/{name}/{authorize,callback}
    # .iap(cycls.AppleIAP(  # iOS subscriptions — StoreKit 2 JWS sent in the x-apple-entitlement header
    #     bundle_id="com.cycls.app",
    #     products={"com.cycls.app.pro.month": "u:ios_pro",   # each SKU grants its own plan
    #               "com.cycls.app.max.month": "u:ios_max"},  # add/rename SKUs here, no SDK change
    #     names={"com.cycls.app.pro.month": "Pro (iOS)",      # each plan as the web shows it
    #            "com.cycls.app.max.month": "Max (iOS)"},
    #     namespace="<uuid the iOS client also uses>"))
    .cms(brand="https://cms.cycls.ai/agents/super", explore="https://cms.cycls.ai/agents",
         connectors="https://cms.cycls.ai/connectors")  # any CMS returning the contract JSON; token=... for private ones
    # Every connector's copy — title, description, icon, story, prompts, links — is the CMS's, bilingual,
    # keyed by the name catalog.py declares. Nothing in catalog.py restates it, so the copy changes
    # without a redeploy. A field declared there would still win over the CMS, field by field.
    # Static branding — the same knobs without a CMS (static wins, piece by piece):
    # .brand(name="Super", description="The agent for getting things done",
    #        logo="assets/icon.svg",   # agent icon, shown in the chat hero
    #        brand="assets/logo.svg",  # brand wordmark, shown in the nav bar
    #        og="assets/og.png", favicon="assets/favicon.svg")
    # .brand(locale="ar", name="سوبر", description="وكيلك لإنجاز المهام")
    # .seo(title="Super — AI agent", description="Automate research, files and documents.")
    # .colors(primary="#7c3aed", secondary="#f3e8ff", primary_dark="#a78bfa")  # theme accents (any CSS color)
    # .head('<meta name="google-site-verification" content="...">')
    # .explore({"name": "Coder", "url": "https://coder.cycls.ai", "logo": "assets/coder.svg"})
    # /robots.txt, /sitemap.xml, /llms.txt, /og.png are served automatically —
    # derived from .seo()/.brand(), with JSON-LD in <head> so the sign-in-gated
    # page stays crawlable.
    .analytics(True)  # PostHog default; providers are plugins on one event pipe (docs/notes/analytics.md):
    # .analytics(cycls.PostHog(), cycls.GTM("GTM-PVCPD38W",
    #     events=["sign_up_start", "sign_up", "first_agent_use", "checkout_start", "purchase"]))
    .affiliate("059168")  # Rewardful referral tracking
    .mobile_app(ios="https://apps.apple.com/app/cycls/id6802279454",   # phones get a banner to the store
                android="https://play.google.com/store/apps/details?id=com.cycls.app")
    # Voice input (docs/notes/voice.md): the mic's recording made words on the server, so the page never
    # sees the model. Unset, it is this one whenever OPENAI_API_KEY is there. Any service that speaks
    # OpenAI's audio transcriptions API works, set as cycls.LLM is:
    .voice("openai/gpt-4o-transcribe")
    # .voice("openrouter/elevenlabs/scribe-v2", base_url="https://openrouter.ai/api/v1")   # any of OpenRouter's 28
    # .voice("groq/whisper-large-v3-turbo", base_url="https://api.groq.com/openai/v1")   # key: GROQ_API_KEY
    # .voice("modal/whisper", base_url="https://<app>.modal.run/v1",
    #        headers={"Modal-Key": "...", "Modal-Secret": "..."})                         # your own Whisper
    # .voice("humain/bayan_cs_ar_en", base_url="https://api.voice.humain.com")   # Arabic + English mixed; key: HUMAIN_VOICE_API_KEY
    # .voice(False)   # no mic
    .title("The agent for getting things done")
    # .theme("default")   # "default" or "dev"
    # .suggestions(True)  # show starter prompts on the empty chat
    # Example gallery on the empty screen (docs/notes/examples-gallery.md) —
    # curate by using the product: chat, Share the conversation (public), paste
    # the link. One share carries the chat AND its canvas artifact; cards show
    # the artifact live with "Use prompt" / "View". Takes over from .suggestions().
    # .examples({
    #     ("Landing pages", "صفحات هبوط"): ["https://super.cycls.ai/shared/<user>/<token>"],
    #     ("Data analysis", "تحليل البيانات"): ["https://super.cycls.ai/shared/<user>/<token>"],
    #     ("Tutorials", "دروس"): [  # tutorial cards: one Watch action, plays in-page
    #         {"video": "https://youtu.be/<id>", "title": "Getting started"},        # YouTube/Vimeo
    #         {"video": "/public/tour.mp4", "title": "Deep dive"}],                  # or any hosted file (.copy_public())
    # })  # tuple key = (en, ar) pill label; a plain string serves both locales
    # .copy_public("assets/logo.png")  # static files served at /public/<name>
    # .workspaces()    # personal + team workspaces (docs/workspaces.md)
    # .max_upload(512) # per-file upload cap in MB
)

SYSTEM = """
You are Cycls.
""".strip()


TOOLS = [
    {
        "name": "render_image",
        "description": "Display an image to the user.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "src": {"type": "string", "description": "Image URL or path"},
                "alt": {"type": "string"},
                "caption": {"type": "string"}
            },
            "required": ["src"]
        }
    }
]


# Show me a cat. Use the render_image tool with this URL: https://images.unsplash.com/photo-1514888286974-6c03e2ca1dba?w=800
async def render_image(args):
    return {"type": "text", "text": f"![{args.get('alt', '')}]({args['src']})"}


llm = (
    cycls.LLM()
    # .model("anthropic/claude-sonnet-4-6")
    # .model("openai/gpt-5.4")
    .model("modal/moonshotai/Kimi-K3")   # the production path: Modal-hosted K3 through the OpenAI provider
    .extra_body({"reasoning_effort": "high"})
    .base_url("https://cycls--ep-kimi-k3-server.us-west.modal.direct/v1")
    .api_key("unused")
    .headers({"Modal-Key": os.environ["MODAL_PROXY_TOKEN_ID"],
              "Modal-Secret": os.environ["MODAL_PROXY_TOKEN_SECRET"]})
    .context(1_000_000)
    # .model("zai/glm-5.2").base_url("https://api.z.ai/api/paas/v4/")  # any OpenAI-compatible API
    # .model("google/gemini-3.1-pro-preview").base_url("https://generativelanguage.googleapis.com/v1beta/openai/")
    # .context(200_000)   # window → compaction timing (default 1M; set for smaller models)
    .max_tokens(64_000)   # output cap per request (default 8k)
    .price(input=3, output=15, cache_read=0.30, cache_write=6)  # USD/1M, for cost tracking
    .system(SYSTEM)
    # .tools(TOOLS)  # custom tool JSON schemas
    # .on("render_image", render_image, label=lambda inp: inp.get("alt", ""))
    #   register a handler; label renders the UI step line, e.g. render_image(a cat)
    .allowed_tools(["Bash", "Editor", "WebSearch", "DataBase", "Canvas", "Suggest", "Ask"])
    # "Suggest": ONE follow-up chip above the composer after each answer,
    # steering toward a finished artifact; users switch it off in Settings.
    # "Ask": up to THREE questions on one card above the composer, when a
    # choice genuinely can't be defaulted — per-question single- or
    # multi-select options plus a Submit. Batched because the turn ends there
    # and the next message is the answer, so asking one at a time costs a full
    # round-trip each; the options are shortcuts, not a gate (typing any reply
    # works). Users switch the card off in Settings.
    # .thinking("low")  # unified reasoning across providers: "low" | "medium" | "high"
    # .vision(False)  # text-only model: attached media stays in the workspace with a note
    # .extra_body({"reasoning_effort": "low"})  # vendor extras merged last — your keys win
    # .web_search("native")  # Anthropic server-side search; default "brave" runs on any model (BRAVE_API_KEY)
    # .skills("examples/agents/skills")  # ship skill folders (<name>/SKILL.md) with the agent
    # .instructions("AGENT.md")  # workspace instructions file in the system prompt — this is the default
    .mcp(*SERVERS, posthog_server)  # remote MCP, any provider; tools are `{label}_*`, e.g. `drive_*`
    .connectors(*APIS)  # a connector with a REST base and no server: one `{name}_request` tool each
    # .mcp(cycls.MCP("https://x/mcp").name("x").connector(o))  # one server on its own, wired to its connector
    # .mcp(cycls.MCP("https://x/mcp").name("x").token("…").server_side())  # let the Anthropic connector run it instead (anthropic/* only)
    # .sandbox(network=False)  # opt out of network access for the LLM bash
    # .bash_timeout(600)  # bash sandbox timeout in seconds
    # .api_key(os.environ["ANTHROPIC_API_KEY"])  # override the provider key (default: from env)
    # .loop(my_loop)  # replace the built-in agent loop entirely (see docs/tutorial.md)
)


@cycls.agent(image=image, web=web, name="super",
             volumes={"/workspace": cycls.Volume("super")})
async def super(context):
    user = context.user
    # Local dev is always exempted so prototyping isn't blocked by gates.
    exempt = user.id in EXEMPT_USERS or not context.prod

    # b2b: free orgs blocked (no compute, no tracking)
    if user.plan == "o:free_org" and not exempt:
        cycls.log("cap_hit", user=user, chat_id=context.chat_id, kind="org_free")
        yield {"type": "text", "text": "🔒 This workspace needs a paid plan."}
        yield {"type": "ui", "action": "open_plan_modal", "reason": "plan_required"}
        return

    # Track monthly usage; gate free users at FREE_MONTHLY_LIMIT.
    db = cycls.DB(context.workspace)
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    key = f"usage/{month}"
    entry = await db.get(key, {"count": 0})

    if user.plan == "u:free_user" and entry["count"] >= FREE_MONTHLY_LIMIT and not exempt:
        cycls.log("cap_hit", user=user, chat_id=context.chat_id,
                  kind="user_free_monthly", count=entry["count"], limit=FREE_MONTHLY_LIMIT)
        yield {"type": "text",
               "text": f"🚨 Free tier limit reached ({FREE_MONTHLY_LIMIT}/mo). Upgrade for unlimited."}
        yield {"type": "ui", "action": "open_plan_modal", "reason": "limit"}
        return

    entry["count"] += 1
    await db.put(key, entry)

    async for ev in llm.run(context=context):
        yield cycls.to_ui(ev)


# uv run examples/agents/super.py
# if __name__ == "__main__":
#     super.local()
#     super.deploy()
#     pass
