from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .add_langgraph_route import add_langgraph_route
from .api.copilot import router as copilot_router
from .copilot.service import get_copilot_service
from .langgraph.agent import assistant_ui_graph

app = FastAPI(
    title="Aftersale AI Copilot",
    version="0.2.0",
    description="Ecommerce after-sales agent with RAG evidence checks and human approval.",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


def controlled_chat_fallback(message: str) -> dict:
    return get_copilot_service().run({"message": message})


add_langgraph_route(
    app,
    assistant_ui_graph,
    "/api/chat",
    fallback_runner=controlled_chat_fallback,
)
app.include_router(copilot_router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "aftersales-ai-copilot"}

if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.server:app", host="0.0.0.0", port=8000, reload=True)
