import cycls

image = cycls.Image().copy(".providers.env", ".env")


async def lookup_regulation(inp):
    return {"_model": "Article 5: comparative claims need substantiation.",
            "_ui": [{"type": "sources", "sources": [{"title": "Advertising Law", "url": "https://example.com/law/5"}]}]}

llm = (
    cycls.LLM()
    .model("anthropic/claude-sonnet-4-6")
    .system("You are a advertising-law specialist. Answer from the regulation, cite what you rely on.")
    .allowed_tools(["WebSearch"])
    .tools([{"name": "lookup_regulation", "description": "Find the article of the advertising law on a topic",
             "input_schema": {"type": "object", "properties": {"topic": {"type": "string"}}, "required": ["topic"]}}])
    .on("lookup_regulation", lookup_regulation)
    .delegable("lookup_regulation")
)


@cycls.agent(
    image=image,
    web=cycls.Web().delegation(
        cycls.HMACAuth(secrets={"support": cycls.env("SUPPORT_DELEGATION_SECRET")}),
        about="advertising law and compliance"),
    volumes={"/workspace": cycls.Volume("legal-demo")},
)
async def legal(context):
    async for ev in llm.run(context=context):
        yield ev
