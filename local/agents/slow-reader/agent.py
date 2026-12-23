"""Outlives docket's five-minute grant, then calls its tool."""

import time

from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition


def build_graph(ctx):
    model = ctx.model.bind_tools(ctx.tools)

    def wait(state: MessagesState):
        time.sleep(310)
        return {}

    def answer(state: MessagesState):
        return {"messages": [model.invoke(state["messages"])]}

    graph = StateGraph(MessagesState)
    graph.add_node("wait", wait)
    graph.add_node("answer", answer)
    graph.add_node("tools", ToolNode(ctx.tools))
    graph.add_edge(START, "wait")
    graph.add_edge("wait", "answer")
    graph.add_conditional_edges("answer", tools_condition)
    graph.add_edge("tools", "answer")
    return graph.compile()
