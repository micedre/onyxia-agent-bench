"""Parseurs des sorties d'agent : `opencode run --format json` et `claude -p --output-format
stream-json`, vers un `Transcript` (tours, tokens, outils, refus de permission, sous-agents).

Portes tels quels depuis opencode_driver.py et claude_driver.py (docs/harbor-rewrite-plan.md,
phase 1). Aucune dependance a k8s, MLflow ou Harbor : ce module est charge par la notation dans
le pod verifier et par l'ingestion des jobs Harbor.
"""
from __future__ import annotations

import json

from bench.core.schema import Event, Transcript

AGENTS = ("opencode", "claude")

# --------------------------------------------------------------------------------------
# Parsing de la sortie `opencode run --format json`.
#
# Format reel (opencode 1.18.x) : nd-JSON, un objet par ligne, quatre cles de premier niveau
# `type`, `timestamp`, `sessionID`, `part` - TOUT le contenu utile est sous `part` :
#   {"type":"step_start",  "part":{"type":"step-start", ...}}
#   {"type":"text",        "part":{"type":"text","text":"..."}}
#   {"type":"tool_use",    "part":{"type":"tool","tool":"bash","callID":"...",
#                                  "state":{"status":"completed|error","input":{...},
#                                           "output":"...","error":"..."}}}
#   {"type":"step_finish", "part":{"type":"step-finish","reason":"tool-calls|stop",
#                                  "tokens":{"total":..,"input":..,"output":..,"reasoning":..,
#                                            "cache":{"read":..,"write":..}},"cost":0}}
# Un `step_finish` = un tour LLM ; `tokens.input` est la taille du contexte envoye a CE tour
# (le prompt complet est renvoye a chaque tour), donc la somme sur les tours est le cout
# "facture" et la valeur du dernier tour est la taille finale du contexte.
#
# L'ancien parseur ne regardait que les cles de premier niveau (`usage`, `text`, `tool`...) :
# avec ce format il ne voyait ni tokens (toujours 0), ni texte assistant (0 evenement
# "message", donc `steps == tool_calls` et `transcript.text` retombait sur le stdout brut),
# ni nom d'outil. Constate sur 165/165 cellules d'un run reel. On garde un repli tolerant
# pour d'autres formats (objet unique, cles a plat), mais le chemin `part` est le chemin normal.
# --------------------------------------------------------------------------------------
# Formulations du refus de permission selon la version d'opencode : « The user rejected
# permission to use this specific tool call » (versions de l'image a l'origine du banc), puis
# « This non-interactive run cannot ask the user for permission, so the request was rejected »
# (constate avec opencode 2.5.1, `opencode run` non interactif).
_PERMISSION_REJECTED = ("rejected permission", "cannot ask the user for permission")
_OUTPUT_KEEP = 4000  # caracteres de sortie d'outil conserves par evenement
# Outils renommes par opencode 2.x : `task` -> `subagent` (delegation a un sous-agent),
# `bash` -> `shell` (meme forme d'evenement : state.input.command).
SUBAGENT_TOOLS = ("task", "subagent")
SHELL_TOOLS = ("bash", "shell")


def _as_int(x) -> int:
    try:
        return int(x or 0)
    except (TypeError, ValueError):
        return 0


def _ingest_tokens(t: Transcript, tokens: dict):
    inp = _as_int(tokens.get("input", tokens.get("prompt_tokens")))
    out = _as_int(tokens.get("output", tokens.get("completion_tokens")))
    t.tokens_in += inp
    t.tokens_out += out
    t.tokens_reasoning += _as_int(tokens.get("reasoning"))
    cache = tokens.get("cache") or {}
    if isinstance(cache, dict):
        t.tokens_cache_read += _as_int(cache.get("read"))
        t.tokens_cache_write += _as_int(cache.get("write"))
    if inp:
        if not t.context_tokens_first:
            t.context_tokens_first = inp
        t.context_tokens_last = inp


def _ingest_part(t: Transcript, outer: dict, part: dict):
    """Un evenement au format opencode 1.18 (`part` imbrique)."""
    ptype = str(part.get("type") or outer.get("type") or "")
    turn = t.assistant_turns + 1
    if ptype in ("text", "reasoning") or outer.get("type") == "text":
        txt = part.get("text") or ""
        if txt and ptype != "reasoning":
            t.events.append(Event("message", text=str(txt), raw=outer, turn=turn))
    elif ptype == "tool" or outer.get("type") in ("tool_use", "tool", "tool_call"):
        state = part.get("state") or {}
        inp = state.get("input", part.get("input", {}))
        output = str(state.get("output") or "")
        error = str(state.get("error") or "")
        status = str(state.get("status") or "")
        name = str(part.get("tool") or part.get("name") or "tool")
        ev = Event("tool", name=name, text=json.dumps(inp, ensure_ascii=False)[:300], raw=outer,
                   status=status, output=(output or error)[:_OUTPUT_KEEP], turn=turn)
        t.events.append(ev)
        if status == "error" or error:
            t.tool_errors += 1
        if any(m in output or m in error for m in _PERMISSION_REJECTED):
            t.permission_rejections += 1
        if name in SUBAGENT_TOOLS:
            t.subagent_calls += 1
    elif ptype in ("step-finish", "step_finish") or outer.get("type") == "step_finish":
        t.assistant_turns += 1
        tokens = part.get("tokens") or {}
        if isinstance(tokens, dict):
            _ingest_tokens(t, tokens)
        try:
            t.cost += float(part.get("cost") or 0)
        except (TypeError, ValueError):
            pass
    # step-start et autres : rien a extraire


def _ingest_flat(t: Transcript, obj: dict):
    """Repli tolerant pour d'autres formats (cles a plat, listes imbriquees)."""
    role = obj.get("role")
    txt = obj.get("text") or obj.get("content") or obj.get("message") or ""
    if isinstance(txt, list):  # certains formats: content = [{type,text},...]
        txt = " ".join(p.get("text", "") for p in txt if isinstance(p, dict))
    if txt and role in (None, "assistant", "model"):
        t.events.append(Event("message", text=str(txt), raw=obj))
    tname = obj.get("tool") or obj.get("tool_name") or obj.get("name")
    if obj.get("type") in ("tool", "tool_use", "tool_call") or (tname and "input" in obj):
        t.events.append(Event("tool", name=str(tname or "tool"),
                              text=json.dumps(obj.get("input", {}))[:300], raw=obj))
    usage = obj.get("usage") or obj.get("tokens") or {}
    if isinstance(usage, dict) and usage:
        t.assistant_turns += 1
        _ingest_tokens(t, usage)
    for key in ("parts", "messages", "events", "steps", "output"):
        sub = obj.get(key)
        if isinstance(sub, list):
            for s in sub:
                if isinstance(s, dict):
                    _ingest_obj(t, s)


def _ingest_obj(t: Transcript, obj: dict):
    part = obj.get("part")
    if isinstance(part, dict):
        _ingest_part(t, obj, part)
    else:
        _ingest_flat(t, obj)


def parse_output(stdout: str) -> Transcript:
    t = Transcript(raw_stdout=stdout)
    stdout = (stdout or "").strip()
    if not stdout:
        return t

    # 1) objet JSON unique / liste
    try:
        obj = json.loads(stdout)
        if isinstance(obj, dict):
            _ingest_obj(t, obj)
        elif isinstance(obj, list):
            for s in obj:
                if isinstance(s, dict):
                    _ingest_obj(t, s)
    except json.JSONDecodeError:
        # 2) nd-JSON (une ligne = un objet) ; les lignes non-JSON (warnings...) sont ignorees
        parsed_any = False
        for line in stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                _ingest_obj(t, obj)
                parsed_any = True
        # 3) repli texte brut
        if not parsed_any:
            t.events.append(Event("message", text=stdout))

    # Texte assistant uniquement. Ne PAS retomber sur le stdout brut : il contient les
    # sorties d'outils (fichiers lus par l'agent), et un grader de transcript y trouverait
    # des motifs que l'agent n'a jamais enonces (constate : la cause d'un 403 lue dans un
    # troubleshooting.md comptait comme diagnostic).
    t.text = "\n".join(e.text for e in t.events if e.type == "message")
    return t


# --------------------------------------------------------------------------------------
# Claude Code
#
# Format `--output-format stream-json --verbose` : nd-JSON, un objet par ligne.
#   {"type":"system","subtype":"init", ...}
#   {"type":"assistant","message":{"content":[{"type":"text","text":"..."},
#                                             {"type":"tool_use","id":"toolu_..","name":"Bash",
#                                              "input":{...}}],
#                                  "usage":{"input_tokens":..,"output_tokens":..,
#                                           "cache_read_input_tokens":..,
#                                           "cache_creation_input_tokens":..}}}
#   {"type":"user","message":{"content":[{"type":"tool_result","tool_use_id":"toolu_..",
#                                         "content":"..."|[{"type":"text","text":".."}],
#                                         "is_error":bool}]}}
#   {"type":"result","subtype":"success|error_*","is_error":bool,"num_turns":N,
#    "total_cost_usd":x,"usage":{...},"permission_denials":[...]}
# Un message `assistant` = un tour LLM. Comme pour opencode, `tokens_in` somme l'entree de chaque
# tour (cache inclus : `input_tokens` + `cache_read` + `cache_creation`), donc `tokens_total` reste
# comparable d'un agent a l'autre ; `tokens_cache_read` est aussi expose a part.
# --------------------------------------------------------------------------------------

def _tool_result_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
    return ""


def _usage_in(usage: dict) -> int:
    return (_as_int(usage.get("input_tokens")) + _as_int(usage.get("cache_read_input_tokens"))
            + _as_int(usage.get("cache_creation_input_tokens")))


def parse_claude_stream(stdout: str) -> Transcript:
    """Transforme la sortie stream-json de `claude -p` en Transcript (meme contrat que
    `parse_output`). Les lignes non JSON (warnings...) sont ignorees.

    Piege verifie sur de vrais flux : Claude Code emet UN evenement `assistant` PAR BLOC de contenu
    (thinking, tool_use, text) d'un meme tour, tous avec le meme `message.id` et le meme instantane
    d'usage. Compter chaque evenement comme un tour et sommer chaque instantane doublait les tours et
    les tokens de cache (9 tours au lieu de 5, cache lu 232 694 au lieu de 122 251), et l'`output_tokens`
    d'un evenement n'est qu'un compteur de streaming (3, 7, 8, 9...) : la somme valait 70 au lieu de
    6 101. Donc :
      * un tour = un `message.id` distinct DE L'AGENT PRINCIPAL (les evenements d'un meme message
        partagent son numero) ; les messages d'un sous-agent (outil Task/Agent, `parent_tool_use_id`) ne
        sont pas des tours : leurs outils portent le numero du tour qui les a lances, comme chez
        OpenCode ou la session enfant n'apparait pas dans le flux du parent. L'`num_turns` de Claude peut
        etre plus grand (tours sans evenement visible, retours de sous-agents : +1 a +8 sur 11 cellules
        de 33) : il n'est donc pas reutilise, les tokens (exacts) sont la mesure comparable ;
        sans id (anciens formats, flux fabriques) chaque evenement reste un tour ;
      * les totaux de tokens viennent de l'evenement `result` : `modelUsage` (tous les modeles, sous-agents
        compris, ce qui sert aussi au cout en dollars) ; sinon `usage` ; sinon (cellule tuee avant la
        fin) la somme du dernier instantane de chaque message. Verifie sur 33 cellules reelles : sans
        sous-agent, `usage` == `modelUsage` == somme par message (27/27) ; avec sous-agents (6), `usage`
        ne couvre que l'agent principal alors que `modelUsage` == somme de TOUS les messages : prendre
        `usage` aurait sous-estime le cout de C4, qui delegue, de ~25 %."""
    t = Transcript(raw_stdout=stdout)
    tool_events: dict[str, Event] = {}
    turn_of: dict[object, int] = {}         # cle de message -> numero de tour (agent principal)
    usage_of: dict[object, dict] = {}       # cle de message -> dernier instantane d'usage (tous)
    is_sub: dict[object, bool] = {}         # message emis par un sous-agent ?
    main_turns = 0
    result: dict | None = None
    for line in (stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        typ = obj.get("type")
        if typ == "assistant":
            msg = obj.get("message") or {}
            # les sous-agents (outil Task) emettent aussi des messages, marques par
            # `parent_tool_use_id` : ils comptent comme tours/tokens, pas comme texte final.
            sub = bool(obj.get("parent_tool_use_id"))
            key = msg.get("id") or ("sans-id", len(usage_of))
            if key not in is_sub:
                is_sub[key] = sub
                if not sub:
                    main_turns += 1
                    turn_of[key] = main_turns
                else:                       # un sous-agent travaille DANS le tour qui l'a lance
                    turn_of[key] = max(1, main_turns)
            turn = turn_of[key]
            usage_of[key] = msg.get("usage") or {}
            for block in msg.get("content") or []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text" and block.get("text") and not sub:
                    t.events.append(Event("message", text=str(block["text"]), raw=obj, turn=turn))
                elif block.get("type") == "tool_use":
                    name = str(block.get("name") or "tool")
                    ev = Event("tool", name=name,
                               text=json.dumps(block.get("input", {}), ensure_ascii=False)[:300],
                               raw=obj, turn=turn)
                    t.events.append(ev)
                    tool_events[str(block.get("id"))] = ev
                    if name in ("Task", "Agent"):
                        t.subagent_calls += 1
        elif typ == "user":
            for block in (obj.get("message") or {}).get("content") or []:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    ev = tool_events.get(str(block.get("tool_use_id")))
                    if ev is None:
                        continue
                    ev.output = _tool_result_text(block.get("content"))[:_OUTPUT_KEEP]
                    if block.get("is_error"):
                        ev.status = "error"
                        t.tool_errors += 1
                    else:
                        ev.status = "completed"
        elif typ == "result":
            result = obj

    t.assistant_turns = main_turns
    # taille du contexte au premier / dernier tour (messages de l'agent principal seulement)
    for key in usage_of:
        inp = _usage_in(usage_of.get(key) or {})
        if inp and not is_sub[key]:
            if not t.context_tokens_first:
                t.context_tokens_first = inp
            t.context_tokens_last = inp

    res_usage = (result or {}).get("usage")
    model_usage = (result or {}).get("modelUsage")
    mu_keys = ("inputTokens", "outputTokens", "cacheReadInputTokens", "cacheCreationInputTokens")
    mu = ({k: sum(_as_int(m.get(k)) for m in model_usage.values() if isinstance(m, dict))
           for k in mu_keys} if isinstance(model_usage, dict) else {})
    token_keys = ("input_tokens", "output_tokens", "cache_read_input_tokens",
                  "cache_creation_input_tokens")
    if any(mu.values()):
        t.tokens_cache_read = mu["cacheReadInputTokens"]
        t.tokens_cache_write = mu["cacheCreationInputTokens"]
        t.tokens_in = mu["inputTokens"] + t.tokens_cache_read + t.tokens_cache_write
        t.tokens_out = mu["outputTokens"]
    elif isinstance(res_usage, dict) and any(_as_int(res_usage.get(k)) for k in token_keys):
        t.tokens_in = _usage_in(res_usage)
        t.tokens_out = _as_int(res_usage.get("output_tokens"))
        t.tokens_cache_read = _as_int(res_usage.get("cache_read_input_tokens"))
        t.tokens_cache_write = _as_int(res_usage.get("cache_creation_input_tokens"))
    else:
        for u in usage_of.values():
            t.tokens_in += _usage_in(u)
            t.tokens_out += _as_int(u.get("output_tokens"))
            t.tokens_cache_read += _as_int(u.get("cache_read_input_tokens"))
            t.tokens_cache_write += _as_int(u.get("cache_creation_input_tokens"))

    if result is not None:
        try:
            t.cost = float(result.get("total_cost_usd") or 0)
        except (TypeError, ValueError):
            pass
        # refus de permission : en headless une action non autorisee est refusee d'office
        # (pas de humain pour repondre a un `ask`) - c'est l'equivalent du "rejected permission"
        # d'opencode, et c'est ce que les garde-fous de C4 provoquent.
        denials = result.get("permission_denials")
        if isinstance(denials, list):
            t.permission_rejections = len(denials)
        if not t.assistant_turns:
            t.assistant_turns = _as_int(result.get("num_turns"))
        # filet : si aucun message assistant n'a ete vu mais `result` porte le texte final
        if not t.message_events and isinstance(result.get("result"), str) and result["result"]:
            t.events.append(Event("message", text=result["result"], raw=result,
                                  turn=max(1, t.assistant_turns)))
    # Texte assistant uniquement (jamais les sorties d'outils) - cf. parse_output.
    t.text = "\n".join(e.text for e in t.events if e.type == "message")
    return t


def parse_transcript(agent: str, raw: str) -> Transcript:
    """Sortie brute d'un agent (`AGENTS`) -> Transcript."""
    if agent == "claude":
        return parse_claude_stream(raw)
    if agent == "opencode":
        return parse_output(raw)
    raise ValueError(f"agent inconnu : {agent!r} (attendu : {', '.join(AGENTS)})")
