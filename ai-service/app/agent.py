import logging
import re

from .classifier import ANALYSIS_MODELS
from .config import Settings
from .gemini import generate_json


logger = logging.getLogger("flowdesk.agent")

LOCAL_AGENT_MODEL = "flowdesk-local-agent"
CAPABILITY_REPLY = (
    "I can help with this Flowdesk workspace only. "
    "I can search and count tickets, look up customers, answer from the knowledge base, "
    "and prepare a ticket change for your approval. "
    "Ask me about one of those."
)
_WORKSPACE = re.compile(
    r"\b(tickets?|customers?|knowledge|documents?|docs|documentation|cv|resumes?|sources?|"
    r"guides?|invoices?|billing|payments?|deposits?|withdrawals?|login|exports?|flowdesk|"
    r"comments?)\b|FD-\d+",
    re.I,
)
_FOLLOWUP = re.compile(r"\b(that|those|them|this|these|it|he|she|his|her|their|same|again|ones)\b", re.I)
_OUT_OF_SCOPE = re.compile(
    r"(?i)\b(weather|forecast|jokes?|poems?|riddles?|recipes?|trivia|leetcode|homework)\b|"
    r"write (?:a |me )?(?:poem|joke|story|song|rap)|"
    r"\b(?:python|javascript|typescript|java|golang) (?:code|function|script|program)\b",
)
SCOPE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"in_scope": {"type": "boolean"}},
    "required": ["in_scope"],
}
TOOL_NAMES = (
    "search_tickets",
    "get_customer",
    "search_knowledge_base",
    "create_ticket",
    "update_ticket",
    "add_ticket_comment",
)

PLAN_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "tool_calls": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "name": {"type": "string", "enum": list(TOOL_NAMES)},
                    "arguments": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "query": {"type": "string"},
                            "status": {"type": "string"},
                            "priority": {"type": "string"},
                            "question": {"type": "string"},
                            "customer": {"type": "string"},
                            "health": {"type": "string"},
                            "ticket": {"type": "string"},
                            "title": {"type": "string"},
                            "description": {"type": "string"},
                            "body": {"type": "string"},
                            "is_internal": {"type": "boolean"},
                            "created_within_days": {"type": "integer"},
                            "scope": {"type": "string"},
                        },
                        "required": [
                            "query",
                            "status",
                            "priority",
                            "question",
                            "customer",
                            "health",
                            "ticket",
                            "title",
                            "description",
                            "body",
                            "is_internal",
                            "created_within_days",
                            "scope",
                        ],
                    },
                },
                "required": ["name", "arguments"],
            },
        },
        "reply": {"type": "string"},
    },
    "required": ["tool_calls", "reply"],
}


def plan_message(message: str, settings: Settings, prior: str = "", model: str = "") -> dict:
    if model in ANALYSIS_MODELS:
        settings = settings.model_copy(update={"gemini_model": model})
    message = _with_memory(message, prior)
    if not _allows_workspace(message, prior, settings):
        return {
            "tool_calls": [],
            "reply": CAPABILITY_REPLY,
            "model_name": settings.gemini_model if settings.gemini_api_key else LOCAL_AGENT_MODEL,
        }
    remembered = _complete_write(message)
    if remembered:
        return remembered
    if settings.gemini_api_key:
        try:
            plan = plan_with_gemini(message, settings, prior)
        except RuntimeError as exc:
            logger.warning("Falling back to the local agent planner: %s", exc)
            plan = plan_locally(message)
    else:
        plan = plan_locally(message)
    return _revise_plan(message, prior, plan)


def _with_memory(message: str, prior: str) -> str:
    if not prior.strip() or not _is_slot_reply(message):
        return message
    previous = _last_user_request(prior)
    if not previous:
        return message
    text = previous.lower()
    if not (
        _is_update(text)
        or _is_comment(text)
        or _note_body(previous)
        or "this ticket" in text
        or "the ticket" in text
    ):
        return message
    key = _ticket_label(message)
    if _ticket_label(previous):
        return re.sub(r"\bFD-\d+\b", key, previous, count=1, flags=re.I)
    return f"Ticket {key}. {previous.rstrip(' .')}."


def _last_user_request(prior: str) -> str:
    matches = re.findall(r"(?im)^User:\s*(.+)$", prior)
    return matches[-1].strip() if matches else ""


_SLOT_WORDS = {"it", "its", "the", "ticket", "is", "this", "that", "one", "number", "key", "use"}


def _is_slot_reply(message: str) -> bool:
    if not _ticket_label(message):
        return False
    rest = re.sub(r"\bFD-\d+\b", " ", message, flags=re.I)
    return all(word in _SLOT_WORDS for word in re.findall(r"[a-z0-9]+", rest.lower()))


def _note_body(message: str) -> str:
    match = re.search(
        r"\b(?:add|leave|put|write)\b(?:\s+\w+){0,6}\s+(?:that|saying)\s+(.+)$",
        message,
        re.I,
    )
    if not match:
        return ""
    return match.group(1).strip(" .")[:4000]


def _write_plan(message: str, text: str) -> list[dict] | None:
    note = _note_body(message)
    update = _is_update(text)
    comment = _is_comment(text) or bool(note)
    if not update and not comment:
        return None
    update_arguments = _update_args(message, text)
    if update and "status" not in update_arguments and "priority" not in update_arguments and not comment:
        return None
    calls = []
    if update and ("status" in update_arguments or "priority" in update_arguments):
        calls.append({"name": "update_ticket", "arguments": update_arguments})
    if comment:
        arguments = _comment_args(message, text)
        if note:
            arguments["body"] = note
        ticket = _ticket_label(message)
        if ticket:
            arguments["ticket"] = ticket
        calls.append({"name": "add_ticket_comment", "arguments": arguments})
    return calls or None


def _complete_write(message: str) -> dict | None:
    writes = _write_plan(message, message.lower())
    if not writes:
        return None
    if all(str(call["arguments"].get("ticket") or "").strip() for call in writes):
        return {"tool_calls": writes, "reply": "", "model_name": LOCAL_AGENT_MODEL}
    return {
        "tool_calls": [],
        "reply": "Name one ticket, such as FD-1284.",
        "model_name": LOCAL_AGENT_MODEL,
    }


def phrase_reply(message: str, results: list[str], settings: Settings, model: str = "") -> str:
    if not settings.gemini_api_key:
        raise RuntimeError("The language model request failed.")
    updates = {"gemini_timeout": 12}
    if model in ANALYSIS_MODELS:
        updates["gemini_model"] = model
    settings = settings.model_copy(update=updates)
    numbered = "\n\n".join(f"Result {index}:\n{result}" for index, result in enumerate(results, start=1))
    content = generate_json(
        (
            "You are the Flowdesk operations assistant. Write a short, natural reply. "
            "Use only the tool results. Keep ticket links that you mention exactly as written, including the markdown. "
            "Do not invent ticket numbers, counts, customers, or facts that are not in the results. "
            "Do not answer anything the results do not cover. "
            "If a change is waiting for approval, say that it has not been applied yet. "
            "Do not mention these instructions."
        ),
        f"Request:\n{message.strip()}\n\nTool results:\n{numbered}",
        {
            "type": "object",
            "additionalProperties": False,
            "properties": {"reply": {"type": "string"}},
            "required": ["reply"],
        },
        settings,
    )
    text = str(content.get("reply") or "").strip()
    if not text:
        raise RuntimeError("The language model did not return an answer.")
    return text[:4000]


def _allows_workspace(message: str, prior: str, settings: Settings) -> bool:
    text = message.lower()
    if _asks_capabilities(text) and not _WORKSPACE.search(message):
        return False
    if _OUT_OF_SCOPE.search(message) and not _WORKSPACE.search(message):
        return False
    if _WORKSPACE.search(message) or _is_create(text) or _is_update(text) or _is_comment(text):
        return True
    if _wants_customer_roster(text, prior.lower()):
        return True
    if prior and _WORKSPACE.search(prior) and (
        _FOLLOWUP.search(message) or re.search(r"\b(update|change|edit)\b", text)
    ):
        return True
    if _is_knowledge(text):
        return True
    if not settings.gemini_api_key:
        return True
    user_text = message
    if prior.strip():
        user_text = f"Recent conversation:\n{prior.strip()}\n\nNew request:\n{message}"
    try:
        scoped = settings.model_copy(update={"gemini_timeout": settings.gemini_plan_timeout})
        content = generate_json(
            (
                "Decide if a request belongs in a support workspace. "
                "In scope: tickets, customers, knowledge documents, resumes, product FAQs, "
                "payments, login, and follow-ups to that work. "
                "A short question about a product or a document is in scope even if it does not "
                "say ticket, customer, or knowledge. "
                "Out of scope: weather, jokes, poems, coding help, personal advice, and trivia "
                "unrelated to this workspace. "
                "Set in_scope to false only when the request is outside the workspace."
            ),
            user_text,
            SCOPE_SCHEMA,
            scoped,
        )
    except RuntimeError:
        logger.warning("Scope check failed. Treating the request as a knowledge question.")
        return True
    return content.get("in_scope") is not False


def _asks_capabilities(text: str) -> bool:
    return any(
        phrase in text
        for phrase in (
            "what can you do",
            "what do you do",
            "how can you help",
            "what can you help",
            "who are you",
            "your capabilities",
        )
    )


def plan_locally(message: str) -> dict:
    text = message.lower()
    writes = _write_plan(message, text)
    if writes:
        calls = writes
    elif _is_create(text):
        calls = [{"name": "create_ticket", "arguments": _create_args(message, text)}]
    elif _is_update(text):
        calls = [{"name": "update_ticket", "arguments": _update_args(message, text)}]
    elif _wants_customer_roster(text):
        calls = [{"name": "get_customer", "arguments": {"scope": "all"}}]
    elif _wants_ticket_count(text):
        calls = [{"name": "search_tickets", "arguments": _ticket_count_args(text)}]
    else:
        calls = []
        if _is_ticket_search(text):
            calls.append({"name": "search_tickets", "arguments": _ticket_search_args(text)})
        if _is_customer_lookup(text):
            calls.append({"name": "get_customer", "arguments": _customer_args(message, text)})
        if _is_knowledge(text):
            calls.append(
                {"name": "search_knowledge_base", "arguments": {"question": message.strip()}}
            )
    if not calls:
        return {
            "tool_calls": [],
            "reply": (
                "Ask me to search tickets, look up a customer, search the knowledge base, "
                "or prepare a ticket change for approval."
            ),
            "model_name": LOCAL_AGENT_MODEL,
        }
    return {"tool_calls": calls[:4], "reply": "", "model_name": LOCAL_AGENT_MODEL}


def plan_with_gemini(message: str, settings: Settings, prior: str = "") -> dict:
    settings = settings.model_copy(update={"gemini_timeout": settings.gemini_plan_timeout})
    user_text = message
    if prior.strip():
        user_text = f"Recent conversation:\n{prior.strip()}\n\nNew request:\n{message}"
    try:
        content = generate_json(
            (
                "Choose Flowdesk tools for an operations request. "
                "Use search_tickets for ticket questions. Put one keyword in query, such as export, not the whole sentence. "
                "For how many tickets, set status and leave query empty. Open tickets use status open, not the word open as a query. "
                "Use get_customer with scope all to count or list customers. "
                "Use get_customer with health at_risk for at-risk customers, or query for one named customer. "
                "Use search_knowledge_base for a CV, resume, guide, product FAQ, payment methods, "
                "login help, or any other document topic. "
                "A short phrase such as a product name plus a topic is a knowledge question. "
                "Do not use get_customer for a CV or resume. "
                "Use create_ticket, update_ticket, and add_ticket_comment only when the user asks to change data. "
                "Leave unused argument strings empty, is_internal false, and created_within_days 0. "
                "Do not invent ticket numbers. Put ticket keys such as FD-1284 in the ticket field. "
                "Use the recent conversation when the new request refers to it."
            ),
            user_text,
            PLAN_SCHEMA,
            settings,
        )
    except RuntimeError as exc:
        raise RuntimeError("The language model did not return a tool plan.") from exc
    calls = []
    for call in (content.get("tool_calls") or [])[:4]:
        name = call.get("name")
        arguments = call.get("arguments") or {}
        if name not in TOOL_NAMES or not isinstance(arguments, dict):
            continue
        calls.append({"name": name, "arguments": _drop_empty(arguments)})
    return {
        "tool_calls": calls,
        "reply": str(content.get("reply") or ""),
        "model_name": settings.gemini_model,
    }


SEARCH_FILLER = {
    "bug",
    "bugs",
    "ticket",
    "tickets",
    "unresolved",
    "open",
    "find",
    "show",
    "the",
    "and",
    "for",
    "please",
    "any",
    "about",
    "issue",
    "issues",
    "problem",
    "problems",
}
ROSTER_FOLLOWUPS = {"all", "everyone", "all of them", "list them", "show all", "every one"}


def _revise_plan(message: str, prior: str, plan: dict) -> dict:
    text = message.lower().strip()
    if _wants_ticket_count(text):
        plan["tool_calls"] = [{"name": "search_tickets", "arguments": _ticket_count_args(text)}]
        plan["reply"] = ""
        return plan
    if _wants_customer_roster(text, prior):
        plan["tool_calls"] = [{"name": "get_customer", "arguments": {"scope": "all"}}]
        plan["reply"] = ""
        return plan
    if _is_knowledge(text) and not (_is_create(text) or _is_update(text) or _is_comment(text)):
        if _wants_document(text) or _is_product_question(text) or not plan.get("tool_calls"):
            plan["tool_calls"] = [
                {"name": "search_knowledge_base", "arguments": {"question": message.strip()}}
            ]
            plan["reply"] = ""
            return plan
    revised = []
    for call in plan.get("tool_calls") or []:
        if call.get("name") != "search_tickets":
            revised.append(call)
            continue
        arguments = dict(call.get("arguments") or {})
        query = str(arguments.get("query") or "")
        if query and not re.search(r"\bFD-\d+\b", query, re.I):
            keywords = _search_keywords(query)
            if keywords:
                arguments["query"] = keywords
            else:
                arguments.pop("query", None)
        revised.append({"name": "search_tickets", "arguments": arguments})
    plan["tool_calls"] = revised
    return plan


def _wants_ticket_count(text: str) -> bool:
    if "ticket" not in text:
        return False
    return any(phrase in text for phrase in ("how many", "number of", "count of", "tickets we have"))


def _ticket_count_args(text: str) -> dict:
    arguments = {}
    if "closed" in text:
        arguments["status"] = "closed"
    elif "investigating" in text:
        arguments["status"] = "investigating"
    elif any(word in text for word in ("unresolved", "open")):
        arguments["status"] = "open"
    if "urgent" in text:
        arguments["priority"] = "urgent"
    if "today" in text:
        arguments["created_within_days"] = 1
    if not arguments:
        arguments["scope"] = "all"
    return arguments


def _wants_customer_roster(text: str, prior: str = "") -> bool:
    phrases = (
        "how many customer",
        "number of customer",
        "count of customer",
        "list customer",
        "all customer",
        "customers we have",
        "customer list",
        "our customers",
        "every customer",
    )
    if any(phrase in text for phrase in phrases):
        return True
    return text in ROSTER_FOLLOWUPS and "customer" in prior.lower()


def _search_keywords(query: str) -> str:
    words = re.findall(r"[a-z0-9]+", query.lower())
    kept = [word for word in words if word not in SEARCH_FILLER and len(word) > 2]
    if not kept:
        return ""
    return " ".join(kept[:3])


def _drop_empty(arguments: dict) -> dict:
    cleaned = {}
    for key, value in arguments.items():
        if value in ("", 0, None, False) and key != "is_internal":
            continue
        if key == "is_internal" and value is False:
            continue
        cleaned[key] = value
    return cleaned


def _ticket_search_args(text: str) -> dict:
    arguments: dict = {}
    if "export" in text or "csv" in text:
        arguments["query"] = "export"
    elif "billing" in text or "invoice" in text:
        arguments["query"] = "billing"
    elif "webhook" in text:
        arguments["query"] = "webhook"
    elif "bug" in text:
        arguments["query"] = "bug"
    if "urgent" in text:
        arguments["priority"] = "urgent"
    elif "high priority" in text:
        arguments["priority"] = "high"
    if any(word in text for word in ("unresolved", "open", "investigating")):
        arguments["status"] = "open"
    if "today" in text:
        arguments["created_within_days"] = 1
    if not arguments:
        arguments["status"] = "open"
    return arguments


def _customer_args(message: str, text: str) -> dict:
    if "at risk" in text or "at-risk" in text:
        return {"health": "at_risk"}
    if "critical" in text:
        return {"health": "critical"}
    named = re.search(r"\b(?:customer|for)\s+([A-Za-z][\w&.-]*(?:\s+[A-Za-z][\w&.-]*)?)", message)
    query = named.group(1).strip() if named else ""
    return {"query": query} if query else {"health": "at_risk"}


def _create_args(message: str, text: str) -> dict:
    customer_match = re.search(r"\bfor\s+(.+?)(?:\s+about\b|$)", message, re.I)
    about = re.search(r"\babout\s+(.+)$", message, re.I)
    title = about.group(1).strip(" .") if about else "Customer request from the agent"
    description = message.strip()
    if len(description) < 15:
        description = f"{description} Reported through the operations agent."
    priority = "medium"
    if "urgent" in text:
        priority = "urgent"
    elif "high" in text:
        priority = "high"
    elif "low" in text:
        priority = "low"
    return {
        "title": title[:240],
        "description": description[:4000],
        "customer": customer_match.group(1).strip() if customer_match else "",
        "priority": priority,
    }


def _update_args(message: str, text: str) -> dict:
    arguments = {"ticket": _ticket_label(message)}
    if _has_word(text, "close") or _has_word(text, "closed"):
        arguments["status"] = "closed"
    elif _has_word(text, "resolve") or _has_word(text, "resolved"):
        arguments["status"] = "resolved"
    elif _has_word(text, "reopen") or _has_word(text, "investigating"):
        arguments["status"] = "investigating"
    elif _has_word(text, "waiting"):
        arguments["status"] = "waiting"
    if "urgent" in text:
        arguments["priority"] = "urgent"
    elif "high priority" in text:
        arguments["priority"] = "high"
    return arguments


def _comment_args(message: str, text: str) -> dict:
    body_match = re.search(r"\b(?:that|saying|:)\s+(.+)$", message, re.I)
    body = body_match.group(1).strip() if body_match else message.strip()
    return {
        "ticket": _ticket_label(message),
        "body": body[:4000],
        "is_internal": "internal" in text or "note" in text,
    }


def _ticket_label(message: str) -> str:
    match = re.search(r"\bFD-\d+\b", message, re.I)
    return match.group(0).upper() if match else ""


def _has_word(text: str, word: str) -> bool:
    return re.search(rf"\b{re.escape(word)}\b", text) is not None


def _is_comment(text: str) -> bool:
    return any(_has_word(text, word) for word in ("comment", "note", "reply"))


def _is_create(text: str) -> bool:
    return "ticket" in text and (
        _has_word(text, "create") or "open a" in text or "new ticket" in text
    )


def _is_update(text: str) -> bool:
    return any(
        _has_word(text, word)
        for word in ("close", "closed", "resolve", "resolved", "reopen", "assign")
    ) or "mark " in text


def _is_ticket_search(text: str) -> bool:
    return any(word in text for word in ("ticket", "bug", "export", "urgent", "unresolved", "csv"))


def _is_customer_lookup(text: str) -> bool:
    return "customer" in text or "at risk" in text or "at-risk" in text


def _wants_document(text: str) -> bool:
    if re.search(r"\b(cv|resume|docs|documents|documentation)\b", text):
        return True
    return any(word in text for word in ("knowledge base", "guide"))


def _is_product_question(text: str) -> bool:
    if text in ROSTER_FOLLOWUPS:
        return False
    if _is_create(text) or _is_update(text) or _is_comment(text):
        return False
    if _wants_ticket_count(text) or _wants_customer_roster(text):
        return False
    if _is_ticket_search(text) or _is_customer_lookup(text):
        return False
    return bool(re.search(r"[a-z]{3,}", text))


def _is_knowledge(text: str) -> bool:
    return (
        _wants_document(text)
        or _is_product_question(text)
        or "how " in text
        or "doc" in text
        or "knowledge" in text
    )
