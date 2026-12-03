import os

import cycls

image = cycls.Image().copy(".providers.env", ".env")

llm = (
    cycls.LLM()
    .model("anthropic/claude-sonnet-4-6")
    .system("You are a support assistant. For legal questions, ask the legal specialist and answer from its report.")
    .allowed_tools(["WebSearch"])
    .agents(
        cycls.AgentRef(
            "legal", os.environ.get("LEGAL_URL", "http://localhost:9100"), "advertising law and compliance",
            auth=cycls.HMACAuth("support", secret=cycls.env("SUPPORT_DELEGATION_SECRET")),
            insecure=bool(os.environ.get("LEGAL_URL")),
        ),
        max_depth=2,
        max_calls=4,
    )
)


@cycls.agent(image=image, web=cycls.Web(), volumes={"/workspace": cycls.Volume("support-demo")})
async def support(context):
    async for ev in llm.run(context=context):
        yield ev
