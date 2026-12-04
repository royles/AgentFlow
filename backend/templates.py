"""Starting points for new flows, one per common agent pattern.

Each is a complete, valid flow: pick one, rename the agents, change their
instructions, and run it. The patterns follow the common designs for agent
systems: a single agent with tools, a sequential pipeline, parallel experts with
a synthesiser, a router, a supervisor with specialists, and a writer with a
quality gate.
"""

from backend import flowspec


def _agent(node_id: str, name: str, role: str, instructions: str, **extra) -> dict:
    return {"id": node_id, "type": "agent", "data": {"name": name, "role": role, "instructions": instructions, **extra}}


_IO = [{"id": "input", "type": "input", "data": {"label": "Request"}}, {"id": "output", "type": "output", "data": {"label": "Answer"}}]


def _edges(*pairs) -> list[dict]:
    return [{"source": pair[0], "target": pair[1], "label": pair[2] if len(pair) > 2 else ""} for pair in pairs]


TEMPLATES = [
    {
        "id": "assistant",
        "name": "Assistant with tools",
        "pattern": "Single agent",
        "summary": "One agent that can calculate, check the time and read web pages. The simplest useful flow.",
        "spec": {
            "goal": "Answer the user's question accurately, using tools to check facts and figures.",
            "nodes": _IO + [_agent("assistant", "Assistant", "Answers questions using tools",
                                   "Answer the request directly. Use the calculator for any arithmetic and http_fetch to read pages the user mentions. "
                                   "Say what you checked. If you cannot find something, say so rather than guessing.",
                                   tools=["calculator", "current_time", "http_fetch"])],
            "edges": _edges(("input", "assistant"), ("assistant", "output")),
        },
    },
    {
        "id": "pipeline",
        "name": "Research, write, edit",
        "pattern": "Sequential pipeline",
        "summary": "Each agent hands its work to the next: a researcher gathers facts, a writer drafts, an editor polishes.",
        "spec": {
            "goal": "Produce a clear, accurate, well-structured piece of writing that answers the user's request.",
            "nodes": _IO + [
                _agent("research", "Researcher", "Gathers the facts needed",
                       "List the key facts, figures and open questions needed to answer the request. Use http_fetch for any page the user gives. "
                       "Do not write the final piece.", tools=["http_fetch", "calculator", "notes_write"]),
                _agent("writer", "Writer", "Drafts the answer from the research",
                       "Write a draft that answers the request using only the researcher's facts. Keep it structured with short headings.",
                       tools=["notes_read"]),
                _agent("editor", "Editor", "Tightens and checks the draft",
                       "Edit the draft for clarity and accuracy. Remove anything not supported by the research. Return only the final text."),
            ],
            "edges": _edges(("input", "research"), ("research", "writer"), ("writer", "editor"), ("editor", "output")),
        },
    },
    {
        "id": "panel",
        "name": "Panel of experts",
        "pattern": "Parallel + synthesise",
        "summary": "Three agents look at the request at the same time from different angles; a synthesiser combines their views.",
        "spec": {
            "goal": "Give the user a balanced recommendation that weighs benefits, risks and the numbers.",
            "nodes": _IO + [
                _agent("optimist", "Advocate", "Makes the strongest case for", "Make the strongest honest case in favour. Three to five points."),
                _agent("skeptic", "Skeptic", "Finds the risks and weaknesses", "Identify the main risks, weaknesses and unknowns. Three to five points."),
                _agent("analyst", "Analyst", "Quantifies costs and benefits",
                       "Estimate the costs, benefits and key numbers. Use the calculator for every figure. State your assumptions.", tools=["calculator"]),
                _agent("synth", "Synthesiser", "Weighs the views and recommends",
                       "Weigh the advocate, skeptic and analyst. Give a recommendation, the reasons, and what would change your mind."),
            ],
            "edges": _edges(("input", "optimist"), ("input", "skeptic"), ("input", "analyst"),
                            ("optimist", "synth"), ("skeptic", "synth"), ("analyst", "synth"), ("synth", "output")),
        },
    },
    {
        "id": "router",
        "name": "Support triage",
        "pattern": "Router",
        "summary": "A triage agent reads the request and sends it to the one specialist best placed to answer.",
        "spec": {
            "goal": "Resolve the customer's support request with the right specialist, politely and correctly.",
            "nodes": _IO + [
                _agent("triage", "Triage", "Decides who should handle the request",
                       "Classify the request. Choose billing for payments, invoices and refunds; technical for errors, set-up and how-to; "
                       "general for anything else. Summarise the request in one sentence for the specialist.", router=True),
                _agent("billing", "Billing specialist", "Answers billing questions",
                       "Resolve billing questions. Use the calculator for amounts. Never promise a refund; explain how to request one.", tools=["calculator"]),
                _agent("technical", "Technical specialist", "Answers technical questions",
                       "Diagnose the problem step by step and give clear instructions. Ask for the one detail you need if it is missing."),
                _agent("general", "General support", "Answers everything else", "Answer helpfully and briefly, and say where to get more help."),
            ],
            "edges": _edges(("input", "triage"), ("triage", "billing", "billing"), ("triage", "technical", "technical"),
                            ("triage", "general", "general"), ("billing", "output"), ("technical", "output"), ("general", "output")),
        },
    },
    {
        "id": "supervisor",
        "name": "Supervisor and specialists",
        "pattern": "Agents as tools",
        "summary": "A supervisor plans the work and consults specialist agents as tools, as often as it needs, before answering.",
        "spec": {
            "goal": "Answer complex requests by delegating parts to specialists and combining their results correctly.",
            "nodes": _IO + [
                _agent("supervisor", "Supervisor", "Plans, delegates and answers",
                       "Break the request into parts. Consult the Researcher for facts and the Quant for any numbers. "
                       "Check their answers, then write the final reply yourself.", collaborators=["researcher", "quant"], max_steps=10),
                _agent("researcher", "Researcher", "Finds and summarises facts",
                       "Answer the supervisor's question with facts. Use http_fetch for pages. Cite the address you used.", tools=["http_fetch"]),
                _agent("quant", "Quant", "Does the maths", "Work out the numbers asked for. Use the calculator for every step and show the working.",
                       tools=["calculator"]),
            ],
            "edges": _edges(("input", "supervisor"), ("supervisor", "output")),
        },
    },
    {
        "id": "gated",
        "name": "Writer with a quality gate",
        "pattern": "Evaluator-optimizer",
        "summary": "The judge scores the writer's draft against your request and sends it back with feedback until it is good enough.",
        "spec": {
            "goal": "Write exactly what the user asked for, in the tone and length they asked for.",
            "nodes": _IO + [
                _agent("writer", "Writer", "Writes what was asked",
                       "Write what the request asks for. Match the requested tone, audience and length exactly.",
                       gate={"enabled": True, "threshold": 0.8, "max_retries": 2}),
            ],
            "edges": _edges(("input", "writer"), ("writer", "output")),
        },
    },
]


def list_templates() -> list[dict]:
    return [{**{k: v for k, v in item.items() if k != "spec"}, "spec": flowspec.layout(flowspec.normalise(item["spec"]))} for item in TEMPLATES]


def get(template_id: str) -> dict | None:
    return next((item for item in list_templates() if item["id"] == template_id), None)
