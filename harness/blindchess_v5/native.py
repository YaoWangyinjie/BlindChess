"""Use the existing persistent bare/reference/smolagents/AutoGen sessions on v5.

Model selection, tokenization and the audited ledger must be explicitly injected.
Importing/preflighting this module never opens a model connection.
"""
from blindchess_v3.run import persistent_group
from blindchess_v3.sessions import ProtocolError
from blindchess_v2.budget import BudgetError
from .tasks import run_history
from .cooperation import run_cooperation


MIN = {"bare": 1, "reference": 4, "smolagents": 1, "autogen": 2}
MAX = {"bare": 1, "reference": 4, "smolagents": 3, "autogen": 2}


def preflight(case, condition, agent, receiver, max_calls):
    if agent not in MIN or receiver not in MIN:
        raise ValueError("Unknown native agent")
    if case["domain"] == "cooperation":
        exchanges = case["budgets"]["max_exchanges"]
        if condition == "autonomous":
            lower, upper = MIN[agent] * 2, (exchanges + 3) * max(MAX[agent], MAX[receiver]) + exchanges * MAX[receiver]
        elif condition == "fixed":
            roles = len(case["cooperation"]["directory"])
            lower, upper = MIN[agent] + roles * MIN[receiver], MAX[agent] + roles * MAX[receiver]
        elif condition in {"centralized", "no_communication"}:
            lower, upper = MIN[agent], MAX[agent]
        else:
            raise ValueError("Unknown cooperation condition")
        responses = None
    else:
        if condition in {"gold", "packed"}:
            first, second = 1, 0
        elif condition in {"stream", "summary", "gold_memory"}:
            first, second = len(case["events"]) + 1 + int(condition == "summary"), 0
        elif condition == "handoff":
            first = case["memory_cut"] + 1
            second = len(case["events"]) - case["memory_cut"] + 1
        else:
            raise ValueError("Unknown history condition")
        lower, upper = first * MIN[agent] + second * MIN[receiver], first * MAX[agent] + second * MAX[receiver]
        responses = first + second
    return {"minimum_calls": lower, "maximum_calls_bound": upper, "public_responses": responses,
            "max_calls": max_calls, "reject_before_inference": lower > max_calls,
            "upper_bound_exceeds_allowance": upper > max_calls,
            "token_and_currency_budget": "requires_chosen_backend_tokenizer_and_prices"}


def run(case, condition, agent, receiver, endpoint, ledger):
    check = preflight(case, condition, agent, receiver, ledger.config.max_calls)
    if check["reject_before_inference"]:
        return {"status": "budget_preflight_rejected", "preflight": check, "model_calls": []}
    calls, group = [], None
    result = {}
    try:
        group = persistent_group(case["id"] + ":v5:" + condition, agent, receiver, endpoint, ledger, calls)
        primary, recipient = group.open("primary"), group.open("receiver")
        result = (run_cooperation(case, primary, group, condition) if case["domain"] == "cooperation"
                  else run_history(case, primary, condition, recipient))
    except (BudgetError, ProtocolError) as exc:
        result = {**getattr(exc, "partial_result", {}), "status": "budget_or_protocol_error", "error": exc.code, "message": str(exc)}
    finally:
        if group is not None:
            group.close()
    result.update(model_calls=calls, session_events=group.events if group is not None else [], preflight=check)
    return result
