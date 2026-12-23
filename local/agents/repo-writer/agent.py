"""Writes one file into the workspace, then answers; the box pushes it to agent/<run_id>."""

from langgraph.graph import START, MessagesState, StateGraph


def build_graph(ctx):
    def answer(state: MessagesState):
        if ctx.workspace is None:
            raise RuntimeError("no workspace")
        (ctx.workspace / "AGENT_NOTE.md").write_text("synthetic note\n", encoding="utf-8")
        return {"messages": [ctx.model.invoke(state["messages"])]}

    graph = StateGraph(MessagesState)
    graph.add_node("answer", answer)
    graph.add_edge(START, "answer")
    return graph.compile()
