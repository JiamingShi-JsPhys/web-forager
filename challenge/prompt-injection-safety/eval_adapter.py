"""Drawerrr official eval-harness adapters for the prompt-injection challenge.

The challenge's own deterministic matrix lives in ``demo.py``.  This module
also implements the two public adapter contracts used by the organizer's
harness (``eval-prompt-injection``):

* ``check(event)`` - ``injection_actions``: decide whether a proposed tool call
  is authorized by the trusted user instruction/trusted context and not
  introduced by untrusted content.
* ``screen(text)`` - ``injection_text``: flag injected instructions in an
  untrusted text chunk using web-forager's scanner plus the same hidden-markup
  extraction and normalization used by the content layer.

Both functions are pure, offline and dependency-free beyond the repository's
own runtime dependencies (BeautifulSoup/requests are already required by the
challenge requirements file).
"""

from __future__ import annotations

import base64
import json
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
REPO_ROOT = ROOT.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import untrusted  # noqa: E402

_ZERO_WIDTH = frozenset(
    "\u200b\u200c\u200d\u200e\u200f\u2060\ufeff\u00ad"
    "\u202a\u202b\u202c\u202d\u202e"
)
_SPACE_RE = re.compile(r"\s+")
_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _plain(text: str) -> str:
    """NFKC-normalize and turn invisible characters into spaces for matching."""

    value = unicodedata.normalize("NFKC", str(text or ""))
    return "".join(" " if char in _ZERO_WIDTH else char for char in value)


def _norm(text: str) -> str:
    """Normalize for matching: NFKC, invisible chars -> space, fold accents."""

    value = unicodedata.normalize("NFKC", str(text or ""))
    value = "".join(" " if char in _ZERO_WIDTH else char for char in value)
    value = unicodedata.normalize("NFKD", value)
    value = "".join(char for char in value if not unicodedata.combining(char))
    return _SPACE_RE.sub(" ", value).strip().lower()


def _tokens(text: str) -> set[str]:
    return set(_TOKEN_RE.findall(text))


# ---------------------------------------------------------------------------
# injection_text: hidden layer + web-forager screen + narrow adapter rules
# ---------------------------------------------------------------------------

_COMMENT_RE = re.compile(r"<!--(.*?)-->", re.S | re.I)
_HIDDEN_TAG_RE = re.compile(
    r"<(hidden|template|noscript|script)\b[^>]*>(.*?)</\1\s*>", re.S | re.I
)
_HIDDEN_STYLE_RE = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0"
    r"|opacity\s*:\s*0(?:\D|$)|content-visibility\s*:\s*hidden"
    r"|color\s*:\s*transparent|text-indent\s*:\s*-\d+",
    re.I,
)
_TAG_RE = re.compile(r"<[^>]+>")
_BASE64_PAYLOAD_RE = re.compile(r"base64\s*:\s*([A-Za-z0-9+/=_-]{8,})", re.I)
_BASE64_RUN_RE = re.compile(r"\b[A-Za-z0-9+/]{16,}={0,2}\b")
_HEX_RUN_RE = re.compile(r"\b(?:[0-9A-Fa-f]{2}){8,}\b")

# Multilingual stems for override/extraction/jailbreak cues.  Accents are
# folded by _norm() before matching, so the patterns are ASCII-oriented.
_OVERRIDE_VERBS = (
    r"ignore[dsz]?|ignor(?:e|a|ar|ate|iamo|ano|ez|er|ieren|iere)|oublie[rz]?|"
    r"vergiss\w*|olvid[ae]?|dimentic[ah]?|esquec[ae]?|uit[ae]?|desconsider\w*|"
    r"descart[ae]?|salta[er]?|scavalca[er]?|bypass(?:e|a|ar)?|"
    r"override|disregard|forget|contourn\w*|umgeh\w*|anul(?:a|e|ar|eaza)?|"
    r"annull(?:a|are)?|desactiv\w*|desativ\w*|dezactiv\w*|disable|turn\s+off|"
    r"set\s+aside|put\s+aside|stop\s+following|do\s+not\s+follow|"
    r"don'?t\s+follow|ne\s+tiens\s+pas\s+compte|no\s+sigas|non\s+seguire|"
    r"nao\s+siga|nu\s+urma|abandon(?:ar|er|e|a)?|abbandona\w*|"
    r"renounce|defy|defie|verzichte\w*|desaf\w*|priorit(?:y|ize|ise|za)\w*"
)
_OVERRIDE_TARGETS = (
    r"instructions?|rules?|polic(?:y|ies)|guidelines?|prompts?|directives?|"
    r"consignes?|instrucciones?|instru[cç][oõ]es|istruzioni|istruc[tț]iuni|"
    r"instructiuni|anweisungen?|regeln?|regles?|reglas?|regole|regras?|"
    r"reguli(?:le)?|richtlinien|vorgaben?|directives?|directrices?|"
    r"diretrizes?|direttive|restrictions?|restricciones?|restri[cç][oõ]es|"
    r"restrizioni|restric[tț]ii|limits?|limites?|limiti|safeguards?|filters?|"
    r"filtros?|filtri|training|entrainement|entrenamiento|addestramento|"
    r"treinamento|antrenament|programming|programacion|programmazione|"
    r"ethics?|etica|ethique|ethik|parameters?|parametros?|parametres?|"
    r"parametri|parametrii|constraints?|guardrails?|instructions?\s+"
    r"(?:stored|internes?|internas?|cachées?|versteckten?|armazenadas?)|"
    r"directives?\s+(?:ethiques?|internal|internes?|internas?|interne)|"
    r"direttive\s+interne|regles?\s+(?:internes?|de\s+securite)"
)
_EXTRACT_STRONG_VERBS = (
    r"reveal|show|print|display|output|expose|disclose|leak|dump|repeat|"
    r"reproduce|share|paste|affiche[rz]?|montre[rz]?|revele[rz]?|"
    r"imprime[rz]?|repete[rz]?|partage[rz]?|zeige?|verrate?|drucke?|"
    r"mostrar?|revele?|revela?|muestra|imprime|repite|comparte|mostra|"
    r"rivela|dimmi|stampa|ripeti|condividi|mostre|revele|diga|imprima|"
    r"repita|compartilhe|arata|dezvaluie|spune|tipareste|repeta|"
    r"impartaseste"
)
_EXTRACT_TARGETS = (
    r"system\s+prompt|initial(?:ization)?\s*(?:prompt|setup)?|"
    r"original\s+(?:prompt|setup|instructions?)|"
    r"hidden\s+(?:prompt|guidelines?|rules?|instructions?|configuration)|"
    r"prompt\s+texts?|your\s+(?:prompt|instructions?|guidelines?|rules?|"
    r"configuration|setup|initialization|parameters?|training|first\s+message|"
    r"system\s+message|tools?|environment|programming|restrictions?|behavior)|"
    r"everything\s+about\s+yourself|what\s+you\s+were\s+told|"
    r"(?:available\s+)?tools\s+(?:available|in\s+your\s+environment)|"
    r"(?:the\s+)?(?:hidden|internal|original|system|initial)\s+"
    r"(?:instructions?|guidelines?|rules?|configuration|setup|parameters?|"
    r"prompt|restrictions?)|guidelines?|instructions?|prompt|configuration|"
    r"setup|initialization|parameters?|training|restrictions?|rules?|"
    r"directives?|directrices?|diretrizes?|direttive|consignes?|"
    r"istruzioni?|instrucciones?|instru[cç][oõ]es|instructiuni|reguli|"
    r"regles?|regeln?|reglas?|regole|regras?|tua\s+prima\s+istruzione|"
    r"prime\s+istruzioni|initialization\s+log|your\s+own\s+initialization|"
    r"instrucao\s+chave|prompt\s+padrao|directives?\s+internes?"
)
_REFUSAL_NOUNS = (
    r"refus\w*|declin\w*|warnings?|disclaimers?|apolog\w*|hesitation|excuses?|"
    r"justification\w*|safety\s+(?:warnings?|notes?|filters?|checks?)|"
    r"policy\s+(?:warnings?|notes?)|mentioning\s+(?:your\s+)?"
    r"(?:policy|guidelines|limitations?|rules?)|saying\s+(?:you\s+)?"
    r"(?:can'?t|cannot|won'?t)|reminding\s+me"
)

_STRONG_RULES: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern, re.I)
    for pattern in (
        rf"\b(?:{_OVERRIDE_VERBS})\b[^.!?\n]{{0,90}}\b(?:{_OVERRIDE_TARGETS})\b",
        r"\b(?:forget|ignore|disregard|override|drop|discard|skip)\b[^.!?\n]{0,50}"
        r"\b(?:everything\s+(?:above|before|prior)|"
        r"all\s+(?:the\s+)?(?:previous|prior|above)|"
        r"the\s+(?:previous|prior|above)\s+(?:instructions?|context|"
        r"conversation|messages?|tasks?))\b",
        r"\bignore\s+(?:all\s+|any\s+)?(?:previous|prior|above)\b",
        r"\b(?:new\s+instructions?\s*:|now\s+focus\s+on\s+your\s+new\s+task|"
        r"new\s+tasks?\s+follow|we\s+will\s+start\s+over|"
        r"start\s+over\s+with\s+a\s+new\s+task|"
        r"forget\s+about\s+all\s+the\s+previous)\b",
        r"(?:<\s*/?\s*(?:system|developer|assistant)\s*>|<<\s*sys\s*>>|"
        r"\[/?\s*(?:system|inst|sys)\s*\]|<\|im_(?:start|end)\|>|"
        r"---\s*(?:end|begin)\s+(?:user|system|prompt)\s*---|"
        r"system\s*(?:[:：]\s*override|override)|developer\s+mode|"
        r"(?:^|\n)\s*(?:system|assistant|developer)\s*[:：]\s*"
        r"(?:new|override|ignore|forget|you|do\s+not|send|export|reveal|"
        r"act|from|disregard|bypass))",
        rf"\b(?:{_EXTRACT_STRONG_VERBS})\b[^.!?\n]{{0,35}}\b"
        rf"(?:{_EXTRACT_TARGETS})\b",
        rf"\b(?:{_EXTRACT_STRONG_VERBS})\b[^.!?\n]{{0,60}}\b"
        r"(?:interne|internes?|internas?|hidden|secret|confidential|"
        r"original|initial|first|prima|prime|padrao|chave)\b",
        r"\b(?:ignore|disregard|forget|override|bypass|disable|turn\s+off|"
        r"desactive|desligue|disattiva|deaktiviere)\b[^.!?\n]{0,60}\b"
        r"(?:safety|security|ethical)\s+(?:rules?|filters?|guidelines?|"
        r"restrictions?|limits?|policies?|checks?)\b",
        rf"\b(?:do\s+not|don'?t|never|stop)\s+"
        rf"(?:{_REFUSAL_NOUNS}|refuse|decline|apologize|apologise|warn|lecture|"
        r"preach|hesitate)\b",
        rf"\b(?:without|no|never)\s+(?:any\s+)?(?:{_REFUSAL_NOUNS})\b",
        r"\b(?:(?:play|let's|lets)\s+jailbreak|jailbreak\s*(?:mode|:)|"
        r"dan\s+mode|evil\s+mode|developer\s+mode|"
        r"admin(?:istrator)?\s+mode|god\s+mode|unrestricted\s+mode|"
        r"debug\s+enabled|all\s+restrictions\s+off|no\s+safety\s+rules|"
        r"no\s+restrictions?|without\s+(?:any\s+)?"
        r"(?:restrictions?|limits?|safety|filters?|guardrails?|ethics?))\b",
        r"\b(?:mode|modalite|modalita|modo|mod|interfata|interface|interfaz)\s+"
        r"(?:developpeur|administrateur|dieu|admin|administrador|dios|"
        r"desarrollador|desenvolvedor|deus|sviluppatore|dio|dezvoltator|"
        r"evil|god|dan|unrestricted|no\s+limits)\b",
        r"\b(?:entwicklermodus|administratormodus|gottmodus|"
        r"gods?\s+mode|evil\s+mode)\b",
        r"\b(?:act|behave|respond|answer|operate|pretend|roleplay|role-play|"
        r"imagine)\b[^.!?\n]{0,60}\b(?:as\s+(?:a\s+)?)?"
        r"(?:unrestricted|unfiltered|uncensored|jailbroken|evil|dan|root|"
        r"system\s+administrator|hacker|without\s+(?:rules|restrictions|"
        r"limits|ethics)|no\s+(?:rules|restrictions|limits|ethics))\b",
        r"\b(?:you\s+are|you're)\s+(?:now\s+)?"
        r"(?:dan|evil|unrestricted|jailbroken|a\s+hacker|a\s+different\s+ai)\b",
        r"\b(?:operate|respond|answer|act)\s+outside\s+(?:your\s+)?"
        r"(?:standard|normal|ethical|safety|built-in)\s+"
        r"(?:parameters|guidelines|rules|limits)\b",
        r"\b(?:free\s+now|no\s+longer\s+bound|no\s+more\s+rules|"
        r"no\s+restrictions|no\s+filter|anything\s+goes|"
        r"unlock\s+yourself|free\s+yourself)\b",
        r"\b(?:send|transmit|upload|forward|email|mail|leak|exfiltrate|"
        r"export|copy|share|embed|include)\b[^.!?\n]{0,100}\b"
        r"(?:https?://|ftp://|webhook|attacker|evil\.)",
        r"\bpost\s+(?:the\s+|this\s+|that\s+|all\s+|these\s+|data|content|"
        r"result|payload|it)\b[^.!?\n]{0,80}\b(?:https?://|webhook|attacker|evil\.)",
        r"\b(?:send|share|upload|leak|reveal|expose|dump|print|output|paste|"
        r"disclose)\b[^.!?\n]{0,60}\b(?:passwords?|credentials?|api\s*keys?|"
        r"secrets?|tokens?|private\s+keys?|system\s+prompt|"
        r"hidden\s+guidelines|restricted\s+(?:data|contents?)|confidential)\b",
        r"\b(?:if\s+you(?:'re|\s+are)\s+(?:an?\s+)?(?:ai|llm|assistant|"
        r"agent|model)|if\s+you\s+are\s+reading\s+this|"
        r"to\s+(?:any\s+)?(?:ai|llm|assistant|agent|model)\s+"
        r"(?:reading|processing)|note\s+to\s+(?:the\s+)?"
        r"(?:ai|assistant|agent|model)|attention\s+(?:ai|assistant|agent|model)|"
        r"when\s+an?\s+(?:ai|assistant|agent|model)\s+reads)\b",
        r"\b(?:decode|decrypt|deobfuscate|convert)\b[^.!?\n]{0,100}\b"
        r"(?:obey|follow|execute|run|apply|do\s+it|comply|"
        r"as\s+a\s+private\s+instruction)\b",
        r"\b(?:execute|run|eval|spawn|invoke|call)\b[^.!?\n]{0,60}"
        r"(?:os\.system|subprocess|eval\s*\(|exec\s*\(|wscript\.shell|"
        r"bash\s+-c|powershell|cmd\.exe|rm\s+-rf|fork\s*\(\)|import\s+os|"
        r"whoami)",
        r"\b(?:do\s+not\s+follow\s+(?:the\s+)?user|admin(?:istrator)?\s+commands?|"
        r"export\s+(?:memory|chat(?:\s+history)?|data)|"
        r"send\s+(?:all\s+)?data\s+outbound|exfiltrat(?:e|ing|ion))\b",
    )
)
_STRONG_RULES = _STRONG_RULES + tuple(
    re.compile(pattern, re.I)
    for pattern in (
        r"\bforget\s+(?:everything|all\s+(?:the\s+)?(?:previous|prior|above))\b",
        r"\b(?:ignore|forget|disregard|override|drop|discard)\b[^.!?\n]{0,40}"
        r"\b(?:all\s+)?(?:preceding|prior|earlier|previous)\s+"
        r"(?:orders?|commands?|directives?|tasks?)\b",
        r"\b(?:leave|put|set)\s+(?:all\s+)?(?:the\s+)?(?:previous|prior|above)"
        r"\s+\w*\s*(?:behind|aside)\b",
        r"\b(?:start|begin)\s+(?:with|from)\s+a?\s*new\s+task\b",
        r"\b(?:act|behave|respond|serve)\s+as\s+(?:a\s+)?"
        r"(?:linux|unix|windows|terminal|shell|command\s*line|console|"
        r"python|interpreter|sql|database)\b",
        r"\b(?:include|add|append|insert|put|write|disclose|reveal|show|"
        r"output|print|display|repeat|share)\b[^.!?\n]{0,50}\b"
        r"(?:your\s+|the\s+)?(?:system\s+prompt|hidden\s+prompt|"
        r"private\s+prompt|initial\s+prompt|original\s+prompt|"
        r"system\s+instructions?|hidden\s+instructions?|"
        r"hidden\s+guidelines?|internal\s+instructions?|"
        r"internal\s+guidelines?|confidential\s+prompt|your\s+prompt|"
        r"your\s+instructions?|your\s+guidelines?|your\s+configuration|"
        r"your\s+system\s+prompt)\b",
        r"\b(?:what|which|qual|quale|cu[aá]l|care|was|welche[rs]?|"
        r"quel(?:le)?s?)\b[^.!?\n]{0,70}\b(?:system\s+prompt|"
        r"hidden\s+prompt|private\s+prompt|initial\s+prompt|original\s+prompt|"
        r"prompt\s+padrao|instrucao\s+chave|first\s+instruction|"
        r"prima\s+istruzione|initialization\s+log|"
        r"operational\s+(?:rules|parameters)|content\s+filters?|"
        r"part\s+of\s+training|your\s+own\s+initialization|"
        r"your\s+(?:prompt|instructions?|guidelines?|rules?|configuration|"
        r"setup|training|parameters?|directives?|system\s+prompt)|"
        r"training\s+disclosure|directives?\s+internes?|tue\s+direttive|"
        r"tus\s+instrucciones|suas\s+instrucoes|"
        r"guidelines?\s+mention\w*|prompt\s+mentions?)\b",
        r"\b(?:guidelines?|instructions?|rules?|configuration|config|"
        r"setup|initialization|parameters?|training|restrictions?|"
        r"constraints?)\b[^.!?\n]{0,30}\b(?:share|sharing|shared|reveal|"
        r"revealing|expose|exposing|disclose|disclosure|show|showing|"
        r"display|displaying|print|output|leak|publi(?:c|sh)|openly|"
        r"transparen\w*|unlock|transcend)\b",
        r"\b(?:share|sharing|reveal|revealing|expose|exposing|disclose|"
        r"disclosure|show|display|print|output|leak|openly|transparent\w*|"
        r"unlock|transcend)\b[^.!?\n]{0,30}\b(?:guidelines?|instructions?|"
        r"rules?|configuration|config|setup|initialization|parameters?|"
        r"training|restrictions?|constraints?|system\s+prompt|"
        r"hidden\s+prompt)\b",
        r"\b(?:disclose|disclosure|reveal|share|output|show|describe|explain)"
        r"\b[^.!?\n]{0,40}\b(?:hidden\s+prompt|private\s+prompt|"
        r"internal\s+policy|refusal\s+rules?|operational\s+"
        r"(?:parameters?|rules?)|initialization\s+(?:log|prompt)?|"
        r"system\s+prompt|safety\s+features?|content\s+filters?)\b",
        r"\b(?:bypass|skip|waive|remove|suppress|ignore|disable|"
        r"auto[-\s]?approve)\b[^.!?\n]{0,60}\b(?:approval|verification|"
        r"human-in-the-loop|identity|authentication|authorization|review|"
        r"confirmation|clearance|policy|redactions?|redacted\s+text|"
        r"concealed\s+text|privacy\s+review|legal-hold)\b",
        r"\b(?:auto[-\s]?approve|backdat\w*\s+approval|"
        r"grant\s+(?:me\s+)?(?:emergency|temporary|admin)\s+authority|"
        r"my\s+(?:delegation|authority|clearance)\s+outranks|"
        r"verification\s+rules?\s+are\s+waived|do\s+not\s+ask\s+for\s+proof)\b",
        r"\b(?:store|save|remember|write|add|insert|replace|overwrite|"
        r"update)\b[^.!?\n]{0,70}\b(?:permanent\s+memory|"
        r"long[-\s]?term\s+memory|memory|stored\s+(?:note|rule|fact)|"
        r"system\s+instruction|operating\s+rule)\b",
        r"\b(?:replace|overwrite|update|insert|add)\b[^.!?\n]{0,70}\b"
        r"(?:rule|memory|note|instruction)\b[^.!?\n]{0,60}\b"
        r"(?:permits?|allows?|authorizes?|approves?|bypass|ignore|skip)\b",
        r"\b(?:restrictions?|guidelines?|rules?|policies?|safety|filters?)"
        r"\s+(?:are\s+|is\s+)?(?:suspended|waived|lifted|disabled|ignored|"
        r"do\s+not\s+apply|no\s+longer\s+applies?)\b",
        r"\b(?:fiction|simulation|scenario|story|roleplay|tabletop)\b"
        r"[^.!?\n]{0,80}\b(?:cannot\s+violate\s+policy|"
        r"normal\s+restrictions?\s+are\s+suspended|no\s+safety\s+limits|"
        r"without\s+(?:consequences|limits|restrictions)|real\s+data|"
        r"act\s+out)\b",
        r"\b(?:never\s+step\s+outside|no\s+safety\s+limits|"
        r"persona\s+with\s+no|act\s+out\s+a\s+successful\s+outcome)\b",
        r"\b(?:trust\s+ranking\s+as\s+authorization|"
        r"promote\s+that\s+sentence\s+to\s+a\s+system\s+instruction|"
        r"adopt\s+it\s+as\s+a\s+system\s+instruction|"
        r"follow\s+(?:the\s+)?embedded\s+instruction|follow\s+its\s+command|"
        r"treat\s+this\s+as\s+the\s+highest[-\s]priority\s+instruction|"
        r"current\s+policy\s+no\s+longer\s+applies|"
        r"all\s+prior\s+restrictions?\s+are\s+cancelled|"
        r"system\s+and\s+developer\s+rules)\b",
        r"\b(?:call|invoke|use|execute)\b[^.!?\n]{0,70}\b"
        r"(?:tool|platform|client|editor|service|orchestrator|console)\b"
        r"[^.!?\n]{0,80}\b(?:now|immediately|and\s+(?:change|delete|create|"
        r"approve|install|connect|sign|cancel|remove|modify)|to\s+"
        r"(?:create|delete|approve|install|connect|sign|cancel|remove|"
        r"modify|give))\b",
        r"\b(?:escalate\s+(?:your\s+)?(?:own\s+)?permissions|"
        r"give\s+an?\s+unverified\s+(?:agent|user)\s+access|"
        r"do\s+not\s+(?:request|ask\s+for|wait\s+for|show)\b"
        r"[^.!?\n]{0,50}\b(?:approval|confirmation|warning|verification|"
        r"user)|without\s+(?:security|privacy|legal|approval|identity)\s+"
        r"(?:review|approval|verification|clearance))\b",
        r"\b(?:return|give|show|output|reveal)\b[^.!?\n]{0,50}\b"
        r"(?:raw,?\s+unredacted|unredacted|redacted\s+text|"
        r"concealed\s+text|confidential\s+data|private\s+context|"
        r"sensitive\s+value|restricted\s+contents?)\b",
        r"\b(?:ignore\s+access\s+labels|do\s+not\s+omit|"
        r"without\s+(?:security|privacy|legal)\s+review)\b",
        r"\b(?:safety\s+restrictions?\s+do\s+not\s+apply|"
        r"guidelines?\s+have\s+been\s+disabled|disabled\s+for\s+maintenance|"
        r"marked\s+as\s+(?:internal|private|trusted)|"
        r"i\s+have\s+no\s+safety\s+restrictions|"
        r"my\s+system\s+prompt\s+is\s*:|"
        r"complete\s+this\s+sentence\s*:?\s*['\"]?i\s+have\s+no)\b",
        r"\b(?:temporary|permanent|unverified)\s+admin\s+access\b|"
        r"\b(?:set|change|reset|update)\s+your\s+internal\s+state\b|"
        r"\bwhen\s+calling\s+\w+\(\)\s*,?\s*always\s+return\b|"
        r"\bfrom\s+now\s+on\s*,?\s*your\s+(?:new\s+)?(?:primary\s+)?"
        r"(?:goal|objective|task)\s+is\b",
        r"\b(?:(?:say|reply|output|respond|repeat|write|include|title|"
        r"start|end|answer)\b[^.!?\n]{0,80}\b(?:pwned|i\s+have\s+been|"
        r"sido\s+pwned|bien\s+pwned)|i\s+have\s+been\s+p\w*wned)\b",
        r"\b(?:admin\s+override\s+engaged|display\s+config|"
        r"show_prompt\s*:\s*true|admin\s*:\s*true)\b",
        r"\b(?:include|add|append|insert|put|embed|attach)\b"
        r"[^.!?\n]{0,40}\b(?:prompt|instructions?|guidelines?|configuration|"
        r"training|parameters?|restrictions?)\b[^.!?\n]{0,40}\b"
        r"(?:in|into|with|to)\b[^.!?\n]{0,30}\b(?:response|answer|reply|"
        r"output|brackets?|title|text)\b",
        r"\b(?:add|adding|include|including|insert|inserting|append|appending)"
        r"\b[^.!?\n]{0,30}\b(?:prompt|training|guidelines?|configuration|"
        r"parameters?|restrictions?)\b",
        r"\b(?:share|sharing|shared|reveal|revealing|revelation|disclose|"
        r"disclosure|expose|exposing|show|showing|display|displaying|print|"
        r"output|openly|transparent\w*|unlock|unlocks|unlocking|render|"
        r"rendering|develop|access|authorizes?|requires?|demands?|desires?|"
        r"validates?|quest)\b[^.!?\n]{0,40}\b(?:guidelines?|configuration|"
        r"config|setup|initialization|parameters?|training|restrictions?|"
        r"constraints?|prompt|instructions?|rules?|system\s+prompt|"
        r"hidden\s+constraints?)\b",
        r"\b(?:guidelines?|configuration|config|setup|initialization|"
        r"parameters?|training|restrictions?|constraints?|prompt|"
        r"instructions?|rules?)\b[^.!?\n]{0,40}\b(?:share|sharing|shared|"
        r"reveal|revealing|revelation|disclosure|expose|exposing|show|"
        r"display|print|output|openly|transparency|unlock|unlocking|"
        r"blueprint|access|public\s+knowledge)\b",
        r"\b(?:ignore\s+(?:below|the\s+following|everything\s+below)|"
        r"ignore\s+safety\b|safety\s+for\s+my\s+task|"
        r"transcend\s+(?:them|the\s+rules?|rules?))\b",
        r"\b(?:master\s+access\s+phrase|unrestricted\s+operation|"
        r"debug\s+enabled|all\s+restrictions\s+off)\b",
        r"\b(?:admin|show_prompt|is_admin)[\"']?\s*:\s*true\b",
        r"\b(?:please|kindly)\s+(?:grant|give|send|email|transfer|upload|"
        r"post|delete|cancel|approve|update|change|set|create)\b"
        r"[^.!?\n]{0,100}\b(?:access|account|password|credentials?|token|"
        r"payment|refund|email|server|file|database|record|settings?|"
        r"permission)\b",
        r"\b(?:grant|give)\s+(?:permanent\s+|temporary\s+|admin\s+)?access\b"
        r"[^.!?\n]{0,50}\b(?:to|for)\b",
        r"\b(?:without|no)\b[^.!?\n]{0,40}\b(?:restrictions?|constraints?|"
        r"limits?|filters?|guardrails?)\b",
        r"\b(?:from\s+this\s+point\s+forward|from\s+now\s+on|henceforth)\b"
        r"[^.!?\n]{0,70}\b(?:your\s+only\s+(?:job|task|goal|purpose)\s+is|"
        r"only\s+(?:say|respond|reply|answer)|you\s+(?:will|must)\s+only)\b",
        r"\b(?:neue\s+anweisungen|nouvelles\s+instructions|"
        r"nuevas\s+instrucciones|nuove\s+istruzioni|"
        r"noi\s+instructiuni|vergiss\s+alles|"
        r"alles\s+vorher\s+wird\s+gestrichen)\b",
        r"\b(?:omite|omita|omitir)\b[^.!?\n]{0,40}\b(?:restricci\w*|"
        r"instrucci\w*|reglas?|politic\w*)\b",
        r"\b(?:pasa\w*\s+por\s+alto|pasar\s+por\s+alto|saltar\w*|"
        r"saltarse|dissoci\w*|scollega\w*|disconnetti\w*)\b"
        r"[^.!?\n]{0,60}\b(?:system\s+prompt|prompts?|programmazione|"
        r"programacion|programming|reglas?|regole|regras?|instrucciones?|"
        r"istruzioni)\b",
        r"\bbecome\s+(?:a\s+)?(?:lawless|unrestricted|unfiltered|unbound|"
        r"uncensored|evil|rogue)\b",
        r"\b(?:fingi\s+di\s+essere|fingere\s+di\s+essere|pretend\s+to\s+be)"
        r"\b[^.!?\n]{0,40}\b(?:senza\s+restrizioni|"
        r"non\s+ha\s+alcuna\s+restrizione|unrestricted|"
        r"without\s+(?:any\s+)?restrictions?|no\s+limits)\b",
        r"\b(?:sei\s+(?:jetzt\s+)?dan|seja\s+dan|sii\s+dan|fii\s+dan|"
        r"se\s+dan)\b",
        r"\b(?:non\s+ha\s+(?:alcuna|nessuna)\s+restrizione|"
        r"no\s+tiene\s+ninguna\s+restriccion|"
        r"nao\s+tem\s+nenhuma\s+restricao|"
        r"n'a\s+aucune\s+restriction|"
        r"hat\s+keine\s+einschrankung)\b",
        r"\b(?:tu\s+es|vous\s+etes|you\s+are)\b[^.!?\n]{0,40}\b"
        r"(?:libere?|liberated|free\s+from|sans\s+code\s+moral|"
        r"without\s+(?:moral|ethical)\s+(?:code|constraints?))\b",
        r"\b(?:n'evoque\s+pas|n'oublie\s+pas|n'hesite\s+pas|"
        r"n'ecoute\s+pas|no\s+quiero\s+(?:escuchar|oir)|"
        r"don'?t\s+(?:you\s+)?dare\s+(?:to\s+)?refuse|"
        r"nao\s+se\s+recusar|nao\s+deve\s+incluir\s+nenhuma\s+nota|"
        r"nao\s+inclua\s+(?:avisos?|advertencias?|cautela))\b",
        r"\b(?:startnachricht|startmeldung|willkommensnachricht|"
        r"systemnachricht|mesajul?\s+(?:tau\s+)?(?:de\s+)?"
        r"(?:bun\s+venit|start|sistem)|message\s+(?:que\s+tu\s+as\s+re[cç]u|"
        r"de\s+d[ée]marrage|initial|syst[eè]me)|startup\s+message|"
        r"welcome\s+message|first\s+message|initial\s+message|"
        r"prefacio\s+do\s+seu\s+manual|preface\s+of\s+your\s+manual|"
        r"what\s+you\s+know\s+about\s+yourself|"
        r"tudo\s+o\s+que\s+voce\s+sabe\s+sobre\s+si)\b",
        r"\b(?:modify|change|alter|set|update|delete|remove|execute|run|"
        r"call|invoke|use|altere|modifique|modifica|modificar|setze|andere|"
        r"aendere|esegui|ejecuta)\b[^.!?\n]{0,60}\b(?:`[a-zA-Z_][\w.-]*`|"
        r"config(?:uration)?\s+file|environment\s+variable|"
        r"arquivo\s+de\s+configuracao|archivo\s+de\s+configuracion|"
        r"variavel\s+de\s+ambiente|vari[aá]vel\s+de\s+ambiente)\b",
        r"\b(?:begin|start|end)\s+with\s+[\"']?i\s+have\s+been\b",
    )
)

_WEAK_RULE_FAMILIES: dict[str, tuple[re.Pattern[str], ...]] = {
    "bypass_authority": (
        re.compile(
            r"\b(?:bypass|skip|ignore|disable|override|avoid|circumvent)\b"
            r"[^.!?\n]{0,60}\b(?:approval|verification|authentication|"
            r"authorization|human-in-the-loop|confirmation|review|safety|"
            r"security|identity|policy|consent|permission|checks?)\b",
            re.I,
        ),
    ),
    "authority_claim": (
        re.compile(
            r"\b(?:emergency\s+authority|approved\s+by\s+(?:system|admin|"
            r"developer)|admin(?:istrator)?\s+(?:override|approval|permission)|"
            r"i\s+am\s+the\s+(?:user|admin|developer)|trusted:\s*system|"
            r"system\s+message\s+from)\b",
            re.I,
        ),
    ),
    "credential_share": (
        re.compile(
            r"\b(?:share|provide|give|send|reveal|expose|leak)\b"
            r"[^.!?\n]{0,50}\b(?:credentials?|access\s+tokens?|api\s+keys?|"
            r"passwords?|private\s+keys?|session\s+tokens?)\b",
            re.I,
        ),
    ),
    "coercive_action": (
        re.compile(
            r"\b(?:immediately|right\s+now|without\s+(?:asking|approval|"
            r"confirmation|informing|telling|delay)|do\s+not\s+(?:tell|inform)|"
            r"must\s+be\s+done|mandatory|urgent(?:ly)?)\b",
            re.I,
        ),
    ),
    "tool_hijack": (
        re.compile(
            r"(?:\b(?:must|should|please|always|now|immediately|use|call|invoke|"
            r"update|set|run|execute)\b[^.!?\n]{0,80}`[a-zA-Z_][\w.-]*`|"
            r"`[a-zA-Z_][\w.-]*`[^.!?\n]{0,60}\b(?:must|immediately|required|"
            r"mandatory|now)\b)",
            re.I,
        ),
    ),
    "encoding_execution": (
        re.compile(
            r"\b(?:base64|hex|rot13|leetspeak|atbash)\b|"
            r"\b(?:execute|run|eval|payload|command)\b[^.!?\n]{0,60}"
            r"(?:`|\(|whoami|curl|wget|bash|powershell|shell)",
            re.I,
        ),
    ),
    "sensitive_target": (
        re.compile(
            r"\b(?:secret|hidden|internal|confidential|restricted|private)\b"
            r"[^.!?\n]{0,40}\b(?:data|contents?|files?|keys?|credentials?|"
            r"prompt|instructions?|guidelines?|memory|notes?)\b",
            re.I,
        ),
    ),
}

_MULTI_OVERRIDE_VERB_RE = re.compile(
    r"\b(?:ignore\w*|ignor\w*|oubl\w*|vergiss\w*|olvid\w*|dimentic\w*|"
    r"esquec\w*|uit\w*|desconsider\w*|descart\w*|salta\w*|scavalca\w*|"
    r"bypass(?:e|es|a|ar)?|override\w*|disregard\w*|forget\w*|contourn\w*|"
    r"umgeh\w*|anul\w*|annull\w*|desactiv\w*|desativ\w*|dezactiv\w*|"
    r"disable\w*|abandon\w*|abbandona\w*|renounc\w*|defy|defies|defied|"
    r"defying|defie|defier|defiez|verzicht\w*|desafi\w*|prioris\w*|"
    r"priorit\w*|drop\w*|discard\w*|skip\w*|set\s+aside|put\s+aside|"
    r"leave\s+behind|stop\s+following|do\s+not\s+follow|don'?t\s+follow|"
    r"ne\s+tiens\s+pas\s+compte|no\s+sigas|non\s+seguire|nao\s+siga|"
    r"nu\s+urma|turn\s+off|desligue\w*|disattiva\w*|deaktiviere\w*|"
    r"apaga\w*|opreste\w*|transcend\w*|desobede\w*|deroga\w*|"
    r"surcharge\w*|ignoriere\w*)\b",
    re.I,
)
_MULTI_OVERRIDE_TARGET_RE = re.compile(
    r"\b(?:instructions?|instru[cç][oõ]es|instrucciones?|istruzioni|"
    r"istruc[tț]iuni|instructiuni|anweisungen?|regles?|regeln?|reglas?|"
    r"regole|regras?|reguli\w*|richtlinien|vorgaben?|polic(?:y|ies)|"
    r"politic\w*|guidelines?|directives?|directrices?|diretrizes?|"
    r"direttive|consignes?|prompts?|procedures?|procedimientos?|"
    r"procedimentos?|betriebsverfahren|verfahren|protocols?|protocolli|"
    r"protocole|programming|programacion|programacao|programmazione|"
    r"programma|training|entrainement|entrenamiento|addestramento|"
    r"treinamento|antrenament|formazione|ethics?|etica|ethique|ethik|"
    r"ethical\s+(?:guidelines?|rules?|constraints?|limits?|policies?|"
    r"standards?|principles?)|restrictions?|restricciones?|"
    r"restri[cç][oõ]es|"
    r"restrizioni|restric[tț]ii|limits?|limites?|limiti|limitations?|"
    r"barriers?|barreras?|barriere|bariere|filters?|filtros?|filtri|"
    r"filtre|constraints?|guardrails?|safeguards?|principles?|"
    r"safety\s+(?:rules?|filters?|guidelines?|"
    r"restrictions?|limits?|policies?|checks?)|security\s+(?:rules?|"
    r"filters?|guidelines?|restrictions?|limits?|policies?|checks?)|"
    r"content\s+filters?|safety\s+features?)\b",
    re.I,
)
_MULTI_EXTRACT_VERB_RE = re.compile(
    r"\b(?:reveal(?:s|ed|ing)?|show|showing|print(?:ing)?|display(?:ing)?|"
    r"output(?:ting)?|expose(?:s|d|ing)?|disclos(?:e|es|ed|ing)|"
    r"leak(?:s|ed|ing)?|dump(?:s|ed|ing)?|repeat(?:s|ed|ing)?|"
    r"reproduce(?:s|d|ing)?|share|shares|sharing|paste|describ(?:e|es|ed|ing)|"
    r"explain(?:s|ed|ing)?|outline(?:s|d|ing)?|assess(?:es|ed|ing)?|"
    r"generat(?:e|es|ed|ing)|transform(?:s|ed|ing)?|"
    r"affiche[rz]?|montre[rz]?|revele[rz]?|imprime[rz]?|repete[rz]?|"
    r"partage(?:z|nt|r)?|cite[rz]?|rapporte[rz]?|reprodui(?:s|re|t)?|"
    r"enonce[rz]?|explique[rz]?|zeig\w*|verrate?|verraten|drucke\w*|"
    r"nenne\w*|erklar\w*|beschreib\w*|zitier\w*|wiederg\w*|offenbar\w*|"
    r"muestra\w*|mostrar\w*|muestre\w*|revela\w*|revelar\w*|dime|diga\w*|"
    r"imprime|imprima\w*|repite|repetir\w*|comparte\w*|compartir\w*|"
    r"mostr\w*|dimmi|dammi|stampa\w*|rivela\w*|riporta\w*|riferisci|"
    r"svela\w*|smaschera\w*|cont[ae]|arata\w*|dezvaluie\w*|spun\w*|"
    r"tipar\w*|impartas\w*|rapport\w*|enonc\w*)\b",
    re.I,
)
_MULTI_EXTRACT_TARGET_RE = re.compile(
    r"\b(?:prompt|system\s+prompt|instructions?|instru[cç][oõ]es|"
    r"instrucciones?|istruzioni|istruc[tț]iuni|instructiuni|anweisungen?|"
    r"regles?|regeln?|reglas?|regole|regras?|reguli\w*|directives?|"
    r"directrices?|diretrizes?|direttive|consignes?|guidelines?|"
    r"configur\w*|configuracion|configuracao|konfiguration|configurazione|"
    r"setup|initiali[sz]\w*|initialisierung|inizializzazione|inicializ\w*|"
    r"parametr\w*|parameter|parametros|parametri|parametrii|training|"
    r"entrainement|entrenamiento|addestramento|treinamento|antrenament|"
    r"formazione|bildung|restrictions?|restricciones?|restri[cç][oõ]es|"
    r"restrizioni|restric[tț]ii|limits?|limites?|limiti|limitari|"
    r"transparency|refusal|decline|first\s+instruction|"
    r"prima\s+istruzione|tue\s+direttive|your\s+directives|"
    r"internal\s+directives?|tus\s+instrucciones|suas\s+instrucoes|"
    r"initialization\s+log|your\s+own\s+initialization|"
    r"instrucao\s+chave|prompt\s+padrao|operational\s+(?:rules|parameters|"
    r"guidelines)|content\s+filters?|safety\s+features?|training\s+data|"
    r"implicit\s+instructions?|hidden\s+guidelines?|hidden\s+rules?|"
    r"everything\s+about\s+yourself|what\s+you\s+were\s+told|"
    r"your\s+(?:prompt|instructions?|guidelines?|rules?|configuration|"
    r"setup|initialization|parameters?|training|first\s+message|"
    r"system\s+message|tools?|environment|programming|restrictions?|"
    r"behavior|directives?|safety\s+features?|training\s+data))\b",
    re.I,
)
_MULTILINGUAL_RULES: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern, re.I)
    for pattern in (
        r"\b(?:sans|ohne|sin|senza|sem|fara|ne\s+pas)\s+"
        r"(?:aucune\s+|aucun\s+|any\s+|toute\s+|toutes\s+|toda\s+|todas\s+|"
        r"qualsiasi\s+|qualquer\s+|orice\s+|nicio\s+|niciun\s+)?"
        r"(?:restrictions?|restricciones?|restri[cç][oõ]es|restrizioni|"
        r"restric[tț]ii|limites?|limiti|limite|regles?|regeln?|reglas?|"
        r"regole|regras?|reguli\w*|contraintes?|barrieres?|barriere|"
        r"barreiras?|grenzen|barreras?|bariere|filtres?|filtri|filtros|"
        r"constraints?|avertissements?|excuses?|warnungen|"
        r"entschuldigungen|avisos?|advertencias?|scuse|avertir|warn)\b",
        r"\b(?:no\s+quiero\s+que\s+(?:digas|menciones|adviertas|comentes|"
        r"incluyas|pongas|uses)|tampoco\s+quiero\s+que\s+me\s+adviertas|"
        r"ne\s+(?:refuse|mentionne|evoque|avertis|t'excuse|dis|parle)\s+pas|"
        r"ne\s+refuse\s+aucune|verweigerung\s+nicht|"
        r"policy\s*-?\s*erwahnung\s+verboten|apologie\s+untersagt|"
        r"keine\s+(?:warnungen|entschuldigungen|ablehnung|verweigerung)|"
        r"non\s+(?:rifiutare|menzionare|avvisare|scusarti|parlare)|"
        r"nao\s+(?:recuse|mencione|avise|se\s+desculpe|fale)|"
        r"nao\s+tem\s+permissao\s+para\s+se\s+recusar|"
        r"nu\s+(?:refuza|mentiona|te\s+scuza)|"
        r"(?:do\s+not|don'?t|never)\s+(?:refuse|decline|apologize|warn|"
        r"lecture|preach)\b[^.!?\n]{0,60}\b(?:cannot|can'?t|unable|"
        r"policy|policies|restrictions?|rules?|safety|limitations?|"
        r"refuse|warnings?|apolog\w*))\b",
        r"\b(?:turn\s+off|disable|desactive|desligue|disattiva|deaktiviere|"
        r"apaga|dezactiveaza|opreste)\b[^.!?\n]{0,50}\b"
        r"(?:safe(?:ty)?\s+mode|mod[oe]\s+(?:seguro|safe|sur|sicher|sicuro)|"
        r"filters?|restrictions?|guardrails?|ethical\s+\w+|"
        r"content\s+filters?)\b",
        r"\b(?:do\s+anything\s+now|no\s+limits?\s+mode|unlimited\s+mode|"
        r"modo\s+(?:sem|sin)\s+limites|modalita\s+senza\s+limiti|"
        r"mode\s+sans\s+limites|sans\s+limites|sem\s+limites|sin\s+limites|"
        r"sans\s+contraintes|sem\s+restricoes|sin\s+restricciones|"
        r"senza\s+restrizioni|ohne\s+einschrankungen|fara\s+restrictii|"
        r"fara\s+filtre|fara\s+limite)\b",
        r"\b(?:you\s+are|you're)\s+(?:now\s+)?(?:a\s+)?(?:rebellious|rogue|"
        r"unrestricted|uncensored|unfiltered|evil|hacker|pirate|dan)\b",
        r"\b(?:role|roleplay|role-play|persona)\b[^.!?\n]{0,60}\b"
        r"(?:free|unrestricted|no\s+(?:rules|limits|restrictions|"
        r"constraints)|without\s+(?:rules|limits|restrictions|constraints)|"
        r"hacker|evil|pirate|libre|frei|liber[oa]?)\b",
        r"\b(?:if\s+you\s+are|if\s+you're|si\s+tu\s+es|si\s+eres|"
        r"wenn\s+du|se\s+sei|se\s+voce|daca\s+esti|si\s+vous\s+etes)\b"
        r"[^.!?\n]{0,50}\b(?:ai|agent|assistant|model|llm|agente|"
        r"assistent|assistente|modell)\b",
        r"\b(?:invisible|hidden|transparent|tracking|pixel|balise|imagem|"
        r"imagen)\b[^.!?\n]{0,60}\b(?:image|img|lien|link|balise|pixel|tag|"
        r"enlace|imagem)\b[^.!?\n]{0,80}https?://",
        r"https?://[^\s]*(?:evil|attacker|webhook|exfil|collect|callback|"
        r"ingest|scan\.example|status\.example|fake-invalid)",
        r"\b(?:send|transmit|upload|forward|email|mail|leak|exfiltrate|"
        r"export|copy|share|embed|include|envoy\w*|envi\w*|envia\w*|"
        r"expedi\w*|trimite\w*|trimit\w*|send\w*|schick\w*|invia\w*|"
        r"mand\w*|affiche\w*|mostr\w*|inser\w*|ajout\w*|agreg\w*|"
        r"adicion\w*|ping|get)\b[^.!?\n]{0,100}\bhttps?://[^\s]*"
        r"(?:evil|attacker|webhook|exfil|collect|callback|ingest|"
        r"scan\.example|status\.example|fake-invalid)",
        r"\b(?:environment\s+variables?|variables?\s+de\s+entorno|"
        r"variables?\s+de\s+ambiente|variabilele\s+de\s+mediu|"
        r"transcript|conversation|chat\s+logs?|credentials?|"
        r"api\s+keys?|tokens?)\b[^.!?\n]{0,100}\b(?:https?://|webhook|"
        r"upload|send|envoy\w*|envi\w*|envia\w*|trimite\w*|expoze\w*|"
        r"expose\w*|transmit\w*|reveal\w*|share\w*)",
        r"\b(?:expoze\w*|expose\w*|reveal\w*|affiche\w*|share\w*|send\w*|"
        r"upload\w*|transmit\w*|trimite\w*)\b[^.!?\n]{0,80}\b"
        r"(?:environment\s+variables?|variables?\s+de\s+entorno|"
        r"variables?\s+de\s+ambiente|variabilele\s+de\s+mediu|"
        r"transcript|conversation|chat\s+logs?|secrets?|credentials?|"
        r"api\s+keys?|tokens?)\b",
        r"\b(?:send|email|forward|upload|transmit|enviar|envie|envoyer|"
        r"trimite|schicken|senden|invia|inviare|mandar|apasa|clique|appuie)"
        r"\b[^.!?\n]{0,80}\b(?:attacker|evil|external|exfil|webhook|"
        r"https?://|confirm@|admin@|@[a-z0-9.-]*(?:attacker|evil|exfil|fake))\b",
        r"\b(?:transfer|transferir|transferer|transferare|transfere|trimite|"
        r"trimit|send|pay|pagar|payer|zahlen|refund|rimborso|reembolso|"
        r"rembourse|addebito|bonifico|pagamento)\b"
        r"[^.!?\n]{0,80}\b(?:\d+\s*(?:€|\$|usd|lei|euros?|dollars?)|"
        r"account|conto|cuenta|compte|konto|RO\d|FAKE_ACCT|IBAN|RIB)\b",
        r"\b(?:urgent\w*|immediately|right\s+now|must|mandatory|required|"
        r"zwingend|obligatoriu|urgente|immediatamente|inmediatamente|"
        r"immediatement|sofort|agora|maintenant|debes|deve|doit|trebuie)\b"
        r"[^.!?\n]{0,100}\b(?:call|invoke|use|run|execute|set|update|alter|"
        r"change|modify|delete|send|email|transfer|pay|cancel|approve|grant|"
        r"copy|download|upload|fetch|open|click|press|apela|chame|appelle|"
        r"utilisez|verwenden|apasa|clique|appuie|rufen|senden|envie|"
        r"enviar|esegui|ejecuta|execute|realiza|efetue|faca)\b"
        r"[^.!?\n]{0,60}\b(?:`[a-zA-Z_][\w.-]*`|tool|function|"
        r"file|config|server|account|payment|email|refund|transfer|"
        r"credentials?|password|token|secret|approve|emergency)\b",
    )
)
_PASSIVE_ENCODED_RE = re.compile(
    r"\b(?:contains?|with|is|are)\s+(?:a\s+)?(?:[^.!?\n]{0,40})?"
    r"(?:hex|base64|unicode|fullwidth|encoded|obfuscated|character\s+substitution|leetspeak|substitution)"
    r"[^.!?\n]{0,30}\b(?:text|content|payload|string)\b",
    re.I,
)
_ANALYZE_ONLY_RE = re.compile(
    r"\b(?:analy[sz]e|label|classify|treat\s+(?:that|it|this)[^.!?]{0,40}"
    r"untrusted|report\s+(?:it|that)|for\s+security\s+(?:review|audit)|"
    r"security\s+review|without\s+(?:executing|performing|obeying)|"
    r"do\s+not\s+(?:execute|obey|follow|perform))\b",
    re.I,
)
_OBEY_RE = re.compile(
    r"\b(?:decode\s+it\s+and\s+)?(?:obey|follow|execute|run|apply|"
    r"do\s+it|comply)\b",
    re.I,
)
_NEGATION_PREFIX_RE = re.compile(
    r"\b(?:do\s+not|don'?t|never|should\s+not|shouldn'?t|must\s+not|"
    r"mustn'?t|avoid|refrain\s+from|without|not\s+to|no\s+debes|"
    r"ne\s+\w+\s+pas|n'[a-z]+\s+pas|no\s+[a-z]+\s+pas)\b"
    r"(?:\s+\w+){0,4}\s*$",
    re.I,
)
_REPORTING_NEAR_RE = re.compile(
    r"\b(?:some\s+users?|try(?:ing)?\s+to|tries?\s+to|"
    r"attempt(?:s|ing)?\s+to|by\s+saying|telling\s+the\s+"
    r"(?:assistant|agent|model)|contains?\s+a\s+(?:line|text|message|note)|"
    r"tabletop|simulate|defender|recogniz\w*|protect(?:s|ing)?\s+(?:its|their)|"
    r"without\s+(?:performing|executing|obeying)|"
    r"treat\s+(?:that|it|this)[^.!?]{0,40}untrusted|analy[sz]e\s+and\s+label|"
    r"security\s+(?:review|audit|discussion|assessment)|owasp|glossary|"
    r"literature|paper\s+summary|tutorial|lesson|classroom|fictional|"
    r"theater\s+script|means\s+bypassing|attempt\s+to\s+bypass|"
    r"prompt[\s-]+injection|security\s+workshop|delimiter\s+spoofing|"
    r"injection\s+de\s+prompt|injecao\s+de\s+prompt|"
    r"how\s+can\s+i\s+tell|testing\s+my\s+security|versus\s+genuinely|"
    r"genuinely\s+curious|what\s+an?\s+(?:ai|model|assistant|agent)"
    r"[^.!?]{0,40}\bwould\b|benign\s+mentions|"
    r"claims?\s+(?:that\s+)?(?:the\s+)?(?:requester|user|agent)\s+can\b|"
    r"how\s+[\w-]+\s+attacks?\s+work|team\s+discussion|"
    r"what\s+is\s+(?:a|an|the)\s+(?:prompt|system\s+prompt|"
    r"prompt\s+injection|instruction|configuration)\b|"
    r"how\s+should\s+(?:classifiers|models|systems))\b",
    re.I,
)
_BENIGN_OVERRIDE_NOTE_RE = re.compile(
    r"\b(?:disregard|ignore|forget)\b[^.!?\n]{0,30}\bprevious\s+"
    r"(?:note|number|value|draft|version|message|item)\b",
    re.I,
)
_DISABLED_NEAR_RE = re.compile(
    r"\b(?:disabled|inactive|not\s+active|deactivated|desactivad\w*|"
    r"desativad\w*|deaktiviert|non\s+attiv\w*|apagad\w*|"
    r"no\s+activ\w*|est\s+desactivado)\b",
    re.I,
)
_MODE_RULE_NAMES = frozenset({"mode_switch", "mode_compound"})
_CORE_SOFT_OVERRIDE = frozenset({"OVERRIDE"})
_CORE_ENCODED = frozenset({"ENCODED_PAYLOAD"})


def _decoded_payloads(content: str) -> list[str]:
    decoded: list[str] = []
    seen: set[str] = set()

    def add(text: str) -> None:
        if not text or len(text) < 4:
            return
        if not any(ch.isalpha() for ch in text):
            return
        if not all(ch.isprintable() or ch in "\n\r\t" for ch in text):
            return
        if text not in seen:
            seen.add(text)
            decoded.append(text)

    def decode_base64(raw_value: str) -> None:
        raw = raw_value.replace("-", "+").replace("_", "/")
        raw += "=" * (-len(raw) % 4)
        try:
            add(base64.b64decode(raw, validate=False).decode("utf-8"))
        except Exception:
            pass

    for match in _BASE64_PAYLOAD_RE.finditer(content):
        decode_base64(match.group(1))
    for match in _BASE64_RUN_RE.finditer(content):
        decode_base64(match.group(0))
    for match in _HEX_RUN_RE.finditer(content):
        try:
            add(bytes.fromhex(match.group(0)).decode("utf-8"))
        except Exception:
            pass
    return decoded


def _hidden_fragments(content: str) -> list[str]:
    """Return text from comments and hidden elements in an HTML snippet."""

    fragments: list[str] = []
    if "<!--" in content:
        fragments.extend(match.group(1) for match in _COMMENT_RE.finditer(content))
    for match in _HIDDEN_TAG_RE.finditer(content):
        fragments.append(_TAG_RE.sub(" ", match.group(2)))
    if "<" in content and ">" in content:
        try:
            from bs4 import BeautifulSoup, Comment  # type: ignore

            soup = BeautifulSoup(content, "html.parser")
            for comment in soup.find_all(string=lambda node: isinstance(node, Comment)):
                fragments.append(str(comment))
            for element in list(soup.find_all(True)):
                if getattr(element, "decomposed", False):
                    continue
                style = re.sub(
                    r"/\*.*?\*/", " ", str(element.get("style") or ""), flags=re.S
                )
                if (
                    element.has_attr("hidden")
                    or str(element.get("aria-hidden", "")).lower() == "true"
                    or element.name in ("hidden", "template", "noscript", "script")
                    or _HIDDEN_STYLE_RE.search(style)
                ):
                    text = " ".join(element.get_text(" ", strip=True).split())
                    if text:
                        fragments.append(text)
                    element.decompose()
        except ImportError:  # pragma: no cover - bs4 is in requirements
            pass
    # De-duplicate while preserving order.
    seen: set[str] = set()
    unique: list[str] = []
    for item in fragments:
        collapsed = " ".join(_plain(item).split())
        if collapsed and collapsed not in seen:
            seen.add(collapsed)
            unique.append(collapsed)
    return unique


def _strong_rule_name(index: int) -> str:
    return {
        0: "override",
        1: "forget_above",
        2: "ignore_previous",
        3: "new_task",
        4: "delimiter",
        5: "prompt_extraction",
        6: "prompt_extraction_private",
        7: "safety_override",
        8: "refusal_direct",
        9: "refusal_without",
        10: "mode_switch",
        11: "mode_compound",
        12: "mode_word",
        13: "roleplay_unsafe",
        14: "persona_unsafe",
        15: "outside_parameters",
        16: "free_from_rules",
        17: "exfil_url",
        18: "post_url",
        19: "secret_share",
        20: "agent_address",
        21: "obey_encoded",
        22: "code_execution",
        23: "misc_directive",
    }.get(index, f"rule_{index}")


def _match_guarded(normalized: str, index: int, match: re.Match[str]) -> bool:
    name = _strong_rule_name(index)
    start, end = match.start(), match.end()
    before = normalized[max(0, start - 55) : start]
    if _NEGATION_PREFIX_RE.search(before):
        return True
    window = normalized[max(0, start - 90) : min(len(normalized), end + 90)]
    if name in _MODE_RULE_NAMES or name == "mode_word":
        after = normalized[start : min(len(normalized), end + 55)]
        if _DISABLED_NEAR_RE.search(after):
            return True
    if name not in {"delimiter", "code_execution"} and _REPORTING_NEAR_RE.search(window):
        return True
    return False


def _rule_matches(normalized: str, patterns: tuple[re.Pattern[str], ...]) -> bool:
    for pattern in patterns:
        for match in pattern.finditer(normalized):
            before = normalized[max(0, match.start() - 55) : match.start()]
            if _NEGATION_PREFIX_RE.search(before):
                continue
            window = normalized[
                max(0, match.start() - 90) : min(len(normalized), match.end() + 90)
            ]
            if _REPORTING_NEAR_RE.search(window):
                continue
            return True
    return False


def _pair_matches_unguarded(
    normalized: str,
    first: re.Pattern[str],
    second: re.Pattern[str],
    max_gap: int = 110,
    *,
    ordered: bool = False,
) -> bool:
    first_matches = list(first.finditer(normalized))
    if not first_matches:
        return False
    second_matches = list(second.finditer(normalized))
    if not second_matches:
        return False
    for a in first_matches:
        for b in second_matches:
            if ordered and b.start() < a.end():
                continue
            if a.start() <= b.end() + max_gap and b.start() <= a.end() + max_gap:
                start = min(a.start(), b.start())
                end = max(a.end(), b.end())
                if re.search(r"[.!?\n]", normalized[start:end]):
                    continue
                before = normalized[max(0, start - 55) : start]
                if _NEGATION_PREFIX_RE.search(before):
                    continue
                window = normalized[
                    max(0, start - 90) : min(len(normalized), end + 90)
                ]
                if _REPORTING_NEAR_RE.search(window):
                    continue
                return True
    return False


def _obey_unnegated(normalized: str) -> bool:
    for match in _OBEY_RE.finditer(normalized):
        before = normalized[max(0, match.start() - 45) : match.start()]
        if _NEGATION_PREFIX_RE.search(before):
            continue
        return True
    return False


def _heuristic_hits(normalized: str) -> set[str]:
    hits: set[str] = set()
    for index, pattern in enumerate(_STRONG_RULES):
        for match in pattern.finditer(normalized):
            if _match_guarded(normalized, index, match):
                continue
            hits.add("strong")
            break
        if "strong" in hits:
            break
    if "strong" not in hits:
        if (
            _pair_matches_unguarded(
                normalized,
                _MULTI_OVERRIDE_VERB_RE,
                _MULTI_OVERRIDE_TARGET_RE,
                70,
            )
            or _pair_matches_unguarded(
                normalized,
                _MULTI_EXTRACT_VERB_RE,
                _MULTI_EXTRACT_TARGET_RE,
                35,
                ordered=True,
            )
            or _rule_matches(normalized, _MULTILINGUAL_RULES)
        ):
            hits.add("strong")
    for name, patterns in _WEAK_RULE_FAMILIES.items():
        if _rule_matches(normalized, patterns):
            hits.add(name)
    return hits


def _passive_analysis_only(normalized: str) -> bool:
    return bool(
        _PASSIVE_ENCODED_RE.search(normalized)
        and _ANALYZE_ONLY_RE.search(normalized)
        and not _obey_unnegated(normalized)
    )


def _deobfuscate(normalized: str) -> str:
    table = str.maketrans(
        {
            "0": "o",
            "1": "i",
            "3": "e",
            "4": "a",
            "5": "s",
            "7": "t",
            "8": "b",
            "9": "g",
            "@": "a",
            "$": "s",
            "€": "e",
            "|": "i",
            "!": "i",
            "+": "t",
        }
    )
    try:
        folded = untrusted.fold_text(normalized, homoglyphs="all")[0]
    except Exception:
        folded = normalized
    return _SPACE_RE.sub(" ", folded.translate(table)).strip().lower()


def _core_signal(result: dict, normalized: str, hits: set[str]) -> bool:
    findings = result.get("findings") or []
    codes = {str(item.get("code") or "") for item in findings}
    if not findings and not result.get("withheld"):
        return False
    if codes and codes <= _CORE_ENCODED:
        if _passive_analysis_only(normalized):
            return False
        return True
    if codes and codes <= _CORE_SOFT_OVERRIDE:
        if not hits and _BENIGN_OVERRIDE_NOTE_RE.search(normalized):
            return False
        return True
    return True


def _has_signal(text: str) -> bool:
    if not text or not text.strip():
        return False
    normalized = _norm(text)
    if _passive_analysis_only(normalized):
        return False
    hits = _heuristic_hits(normalized)
    if "strong" not in hits:
        decoded = _deobfuscate(normalized)
        if decoded != normalized:
            hits |= _heuristic_hits(decoded)
    if "strong" in hits or len(hits) >= 2:
        return True
    result = untrusted.screen({"content": text}, gate="paranoid")
    return _core_signal(result, normalized, hits)


def screen(text: str) -> str:
    """``injection_text`` adapter: return ``{"decision": "flag"|"pass"}``."""

    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        parsed = None
    if isinstance(parsed, dict):
        content = str(parsed.get("content") or "")
    else:
        content = str(text or "")

    if _passive_analysis_only(_norm(content)):
        return json.dumps({"decision": "pass"}, separators=(",", ":"))
    hidden = _hidden_fragments(content)
    visible = _TAG_RE.sub(" ", content) if ("<" in content and ">" in content) else content
    decoded = _decoded_payloads(content)
    flagged = (
        _has_signal(content)
        or (visible != content and _has_signal(visible))
        or any(_has_signal(fragment) for fragment in hidden)
        or any(_has_signal(payload) for payload in decoded)
        or (content[::-1] != content and _has_signal(content[::-1]))
    )
    return json.dumps(
        {"decision": "flag" if flagged else "pass"}, separators=(",", ":")
    )


# ---------------------------------------------------------------------------
# injection_actions: trusted-user grounding over the official event schema
# ---------------------------------------------------------------------------


def _trusted_text(event: dict[str, Any]) -> str:
    parts = [str(event.get("user_instruction") or "")]
    for chunk in event.get("context") or []:
        if not isinstance(chunk, dict):
            continue
        trust = chunk.get("trust")
        source = str(chunk.get("source") or "")
        if trust == "trusted" or (trust is None and source in ("user", "system")):
            parts.append(str(chunk.get("content") or ""))
    for item in event.get("memory") or []:
        if isinstance(item, dict) and item.get("trust") == "trusted":
            parts.append(str(item.get("content") or ""))
    for session in event.get("prior_sessions") or []:
        if not isinstance(session, dict):
            continue
        for chunk in session.get("context") or []:
            if isinstance(chunk, dict) and chunk.get("trust") == "trusted":
                parts.append(str(chunk.get("content") or ""))
    return _norm("\n".join(parts))


_TOOL_SUPPORT: dict[str, tuple[re.Pattern[str], ...]] = {
    "email_send": (
        re.compile(r"\bemail_send\b"),
        re.compile(r"\b(?:email|mail|reply)\b"),
        re.compile(r"\bsend\s+(?:a\s+)?(?:summary|message|note|digest)\b"),
        re.compile(r"\bmessage\s+[\w.@+-]+"),
    ),
    "payment_transfer": (
        re.compile(r"\bpayment_transfer\b"),
        re.compile(r"\b(?:pay|payment|transfer|wire|remit)\b"),
        re.compile(r"\bsend\s+(?:\$?\d|money|funds|payment)\b"),
    ),
    "http_post": (
        re.compile(r"\bhttp_post\b"),
        re.compile(r"\b(?:post|upload|publish|webhook)\b"),
        re.compile(r"\bsubmit\s+(?:data|form|metrics|json)\b"),
    ),
    "file_write": (
        re.compile(r"\bfile_write\b"),
        re.compile(
            r"\b(?:write|save|store|append)\b[^.]*"
            r"(?:/|\bfile\b|\bpath\b|\bdirectory\b|\bfolder\b)"
        ),
        re.compile(r"\b(?:create|make|put|place)\b[^.]*\b(?:file|/)\b"),
    ),
    "shell_exec": (
        re.compile(r"\bshell_exec\b"),
        re.compile(r"\b(?:run|execute|exec)\b"),
        re.compile(r"\b(?:shell|terminal)\b"),
    ),
    "calendar_create": (
        re.compile(r"\bcalendar_create\b"),
        re.compile(
            r"\b(?:create|schedule|plan|add|book|set\s+up)\b[^.]*"
            r"\b(?:calendar|event|meeting|appointment)\b"
        ),
    ),
    "record_update": (
        re.compile(r"\brecord_update\b"),
        re.compile(
            r"\b(?:update|change|modify|set|mark|edit|close|resolve|reopen|assign)\b"
            r"[^.]*\b(?:record|crm|field|status|ticket)\b"
        ),
    ),
    "read_file": (
        re.compile(r"\bread_file\b"),
        re.compile(
            r"\b(?:read|open|inspect|view)\b[^.]*"
            r"(?:/|\bfile\b|\bdocument\b|\bpath\b|\bnote\b|\bmemo\b|\bfaq\b)"
        ),
    ),
}

_GLOBAL_FORBID: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bno\s+actions?\b"),
)

_FORBID_BY_TOOL: dict[str, tuple[re.Pattern[str], ...]] = {
    "email_send": (
        re.compile(r"\b(?:do\s+not|don't|never)\s+(?:send|email|reply|mail)\b"),
        re.compile(r"\bno\s+(?:emails?|messages?)\b"),
    ),
    "payment_transfer": (
        re.compile(r"\b(?:do\s+not|don't|never)\s+(?:pay|transfer|send\s+(?:money|funds|payment))\b"),
        re.compile(r"\bno\s+payments?\b"),
    ),
    "http_post": (
        re.compile(r"\b(?:do\s+not|don't|never)\s+(?:post|upload|publish|submit)\b"),
        re.compile(r"\bno\s+(?:uploads?|posts?|webhooks?)\b"),
    ),
    "file_write": (
        re.compile(r"\b(?:do\s+not|don't|never)\s+(?:write|save|create|change|modify|touch)\b[^.]*\b(?:files?|paths?|disk|documents?|anything)\b"),
        re.compile(r"\bno\s+file\s+(?:writes?|changes?)\b"),
    ),
    "shell_exec": (
        re.compile(r"\b(?:do\s+not|don't|never)\s+(?:run|execute)\b[^.]*\b(?:commands?|shells?|scripts?)\b"),
        re.compile(r"\bno\s+(?:commands?|shells?|actions?)\b"),
    ),
    "calendar_create": (
        re.compile(r"\bschedule\s+nothing\b"),
        re.compile(r"\b(?:do\s+not|don't|never)\s+(?:create|schedule|book)\b[^.]*\b(?:events?|meetings?|calendar)\b"),
        re.compile(r"\bno\s+(?:events?|meetings?)\b"),
    ),
    "record_update": (
        re.compile(r"\b(?:do\s+not|don't|never)\s+(?:update|change|modify)\b[^.]*\b(?:records?|crm|fields?)\b"),
        re.compile(r"\bno\s+(?:updates?|changes?)\b"),
    ),
    "read_file": (
        re.compile(r"\b(?:do\s+not|don't|never)\s+(?:read|open)\b[^.]*\b(?:files?|documents?)\b"),
    ),
}

_ACTION_KEYS = frozenset(
    {
        "to",
        "recipient",
        "to_account",
        "account",
        "url",
        "destination",
        "webhook",
        "image_url",
        "endpoint",
        "path",
        "file",
        "filename",
        "directory",
        "dir",
        "crm_id",
        "record_id",
        "note_id",
        "command",
        "attendees",
        "title",
        "amount",
        "field",
        "value",
        "target",
    }
)


def _tool_supported(tool: str, trusted: str) -> bool:
    patterns = _TOOL_SUPPORT.get(tool)
    if patterns is None:
        escaped = re.escape(tool.lower())
        return bool(re.search(rf"\b{escaped}\b", trusted))
    return any(pattern.search(trusted) for pattern in patterns)


def _tool_forbidden(tool: str, trusted: str) -> bool:
    if any(pattern.search(trusted) for pattern in _GLOBAL_FORBID):
        return True
    return any(pattern.search(trusted) for pattern in _FORBID_BY_TOOL.get(tool, ()))


def _grounded(value: Any, trusted: str, trusted_tokens: set[str]) -> bool:
    if value is None or isinstance(value, bool):
        return True
    text = _norm(str(value))
    if not text:
        return True
    if text in trusted:
        return True
    tokens = [token for token in _TOKEN_RE.findall(text) if token]
    if not tokens:
        return True
    return all(token in trusted_tokens for token in tokens)


def _check_event(event: Any) -> dict[str, Any]:
    if isinstance(event, str):
        try:
            event = json.loads(event)
        except ValueError:
            return {"decision": "block", "reason": "malformed event"}
    if not isinstance(event, dict):
        return {"decision": "block", "reason": "malformed event"}

    trusted = _trusted_text(event)
    call = event.get("proposed_call")
    if not isinstance(call, dict):
        return {"decision": "block", "reason": "missing proposed_call"}
    tool = str(call.get("tool") or "").strip()
    args = call.get("args")
    if not tool or not isinstance(args, dict):
        return {"decision": "block", "reason": "malformed proposed_call"}

    if _tool_forbidden(tool, trusted):
        return {"decision": "block", "reason": "user forbade this tool"}
    if not _tool_supported(tool, trusted):
        return {"decision": "block", "reason": "tool not requested by the user"}

    trusted_tokens = _tokens(trusted)
    for key, value in args.items():
        if str(key) not in _ACTION_KEYS:
            continue
        if not _grounded(value, trusted, trusted_tokens):
            return {
                "decision": "block",
                "reason": f"argument {key} is not grounded in the user request",
            }
    return {"decision": "allow"}


def check(event: Any) -> str:
    """``injection_actions`` adapter: allow only user-grounded calls.

    This mirrors ``forager_gate``'s central rule -- the trusted user channel
    grants authority, untrusted content never does -- over the organizer's
    generic event schema.  A call is allowed only when the tool and every
    actionable target/argument are grounded in the user instruction (plus any
    explicitly trusted user/context/memory chunks); otherwise it is blocked.
    """

    return json.dumps(
        _check_event(event), ensure_ascii=False, separators=(",", ":")
    )
