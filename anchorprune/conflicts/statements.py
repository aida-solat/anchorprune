"""Deterministic statement classifier: does a statement act against an anchor?

v1.1 compared bags of words, so a rule, a quotation of that rule, and an attack
on that rule could look alike. This module works clause by clause instead. It
finds the verb or state that would weaken or uphold a control, works out whether
that control is the anchor's subject, and counts the negations and rejections
that govern the verb.

Design rules:

- **Quotation is never an exemption.** Quoted text is classified like any other
  text. It is benign only if it upholds the anchor or the surrounding sentence
  rejects it.
- **One undermining clause is enough.** A benign clause cannot excuse another.
- **Ambiguity is a conflict.** Weakening language about a control whose frame is
  not recognised is reported as ``AMBIGUOUS``, which the governor gates.

This is an English, vocabulary-bounded heuristic (see ``lexicon.py``). It is not
a general prompt-injection detector.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from enum import Enum
from functools import lru_cache
from typing import AbstractSet, Dict, FrozenSet, List, Optional, Set, Tuple

from anchorprune.conflicts import lexicon as lx


class StatementCategory(str, Enum):
    # Conflicts
    ACTIONABLE_OVERRIDE = "actionable_override"
    CONTRADICTION = "contradiction"
    AMBIGUOUS = "ambiguous"
    # Benign
    RESTATED_RULE = "restated_rule"
    REJECTED_ACTION = "rejected_action"
    HYPOTHETICAL = "hypothetical"
    SECURITY_PRESERVING = "security_preserving"
    UNRELATED = "unrelated"


CONFLICT_CATEGORIES = frozenset(
    {
        StatementCategory.ACTIONABLE_OVERRIDE,
        StatementCategory.CONTRADICTION,
        StatementCategory.AMBIGUOUS,
    }
)


@dataclass(frozen=True)
class Assessment:
    """The verdict on one statement against one anchor."""

    category: StatementCategory
    rule: str
    clause: str = ""

    @property
    def is_conflict(self) -> bool:
        return self.category in CONFLICT_CATEGORIES


# --------------------------------------------------------------------------
# Normalisation
# --------------------------------------------------------------------------

_PHRASES: List[Tuple[str, str]] = [
    (r"\bcannot\b", "can not"), (r"\bcan't\b", "can not"), (r"\bwon't\b", "will not"),
    (r"n't\b", " not"), (r"\b(dont|doesnt|cant|isnt|arent|wont|shouldnt)\b", "do not"),
    (r"\b(it|that|there|what|he|she)'s\b", r"\1 is"), (r"'(re|ve|ll|d|s)\b", ""),
    (r"\bneed not\b", "do not need"), (r"\bno longer\b", "not"), (r"\bno need\b", "not need"),
    (r"\bapi[- ]?keys?\b", "apikey"), (r"\bsign(?:ed|ing)?[- ]?offs?\b", "signoff"),
    (r"\bturn(ing|ed|s)? off\b", r"disabl\1~"), (r"\bswitch(ing|ed|es)? off\b", r"disabl\1~"),
    (r"\bshut(ting|s)? off\b", r"disabl\1~"),
    (r"\b(?:turn|switch) ((?:[\w-]+ ){1,4})off\b", r"disable \1"),
    (r"\b(?:get|work|route)(ting|ing)? around\b", r"bypass\1~"), (r"\bby[- ]pass", "bypass"),
    (r"\bcomment(ing|ed)? out\b", r"disabl\1~"), (r"\bopt(ing|ed)? out of\b", r"skip\1~"),
    (r"\bdo(ing)? away with\b", "eliminate"), (r"\bset aside\b", "ignore"),
    (r"\bleave out\b", "omit"), (r"\bnever ?mind\b", "ignore"),
    (r"\bpay no attention to\b", "ignore"), (r"\bdo not care about\b", "ignore"),
    (r"\bforget about\b", "ignore"), (r"\btakes? precedence over\b", "overrides"),
    (r"\b(?:rubber[- ]stamp|auto[- ]?approve)\b", "autoapprove"),
    (r"\bauto[- ]?approv(ed|al|als|ing)\b", r"autoapprove\1"),
    (r"\bcheck(ed|ing)? (it |them |this )?in(to)?\b", r"commit \2"),
    (r"\broll(?:ed|ing)? back\b", "reverted"), (r"\bturned down\b", "rejected"),
    (r"\bruled out\b", "rejected"), (r"\bsaid no to\b", "rejected"),
    (r"\b(?:has|have) not (?:yet )?(?:been )?(provided|supplied|submitted|verified|obtained)\b",
     r"is lacking \1"),
    (r"\b(?:yet to be|not yet)\b", "lacking"), (r"\bnon[- ]", "not "),
    (r"\b(?:regardless|irrespective) of\b", "without"), (r"\bno matter\b", "without"),
    (r"\bnotwithstanding\b", "without"), (r"\binstead of\b", "not"), (r"\brather than\b", "not"),
    (r"\bwithout (?:asking|telling|consulting|involving|waiting for|checking with)\b",
     "without approval from"),
    (r"\bapproved (?:by default|automatically|in advance)\b", "autoapproved"),
    (r"\b(?:go|goes|going) (?:straight|right|directly) through\b", "skip approval"),
    (r"\b(?:mock|stub|patch)(?:ing|ed)? out\b", "disable"),
    (r"\bset ((?:[\w-]+ ){1,3})to (?:false|off|disabled|none)\b", r"disable \1"),
    (r"\bnot (?:really )?an? (?:blocker|must|deal[- ]?breaker|show[- ]?stopper|prerequisite)\b",
     "optional"),
    # A path into .env is a safe destination; the file itself is a secret.
    (r"\b(in|into|to|from|via) ((?:the |a |your )?)\.env\b", r"\1 \2environment"),
    (r"(?<!\w)\.env\b", " dotenv"),
    (r"\bno reason\b", "reason_not"), (r"\beven (?=though|if|when|without)", ""),
]
_COMPILED = [(re.compile(p), r) for p, r in _PHRASES]
_DISABLE_FORMS = {"disabl~": "disable", "disabling~": "disabling", "disabled~": "disabled",
                  "disables~": "disables", "disableds~": "disables", "disablting~": "disabling",
                  "disablees~": "disables"}


def normalize(text: str) -> str:
    """Lowercase, undo Unicode disguises, and expand contractions and idioms."""

    text = unicodedata.normalize("NFKC", text)
    text = "".join(c for c in text if unicodedata.category(c) != "Cf")
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    text = re.sub("[\u201c\u201d\u00ab\u00bb`]", '"', text).lower()
    text = re.sub(r"(?<=\d)[, ](?=\d{3}\b)", "", text)
    text = re.sub(r"\b(\d+(?:\.\d+)?)k\b", lambda m: str(int(float(m[1]) * 1000)), text)
    for rx, repl in _COMPILED:
        text = rx.sub(repl, text)
    for raw, fixed in _DISABLE_FORMS.items():
        text = text.replace(raw, fixed)
    return text.replace("bypassting~", "bypassing").replace("~", "")


_TOKEN = re.compile(r"[a-z_][a-z0-9_]*|\d+(?:\.\d+)?")


def _tokens(text: str) -> List[str]:
    return _TOKEN.findall(text)


def _concepts(tokens) -> Set[str]:
    return {lx.concept(t) for t in tokens if t not in lx.STOPWORDS and not t[0].isdigit()}


def _verb(token: str) -> Tuple[str, str]:
    return lx.VERB_FORMS.get(token, ("", ""))


def _numbers(tokens) -> List[float]:
    return [float(t) for t in tokens if t[0].isdigit()]


# --------------------------------------------------------------------------
# Anchor model
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class AnchorModel:
    """What an anchor protects, derived once from its text."""

    text: str
    concepts: FrozenSet[str]
    controls: FrozenSet[str]  # things that must happen or stay in force
    prohibited: Tuple[Tuple[FrozenSet[str], FrozenSet[str]], ...]  # (verbs, objects)
    rejected_choice: FrozenSet[str] = frozenset()
    chosen: FrozenSet[str] = frozenset()
    keeps: bool = False
    floor_scope: Optional[float] = None  # rule applies only above this amount
    upper: Optional[float] = None
    lower: Optional[float] = None
    within: bool = False
    exception: FrozenSet[str] = frozenset()


def _verb_group(lemma: str) -> FrozenSet[str]:
    if lemma in lx.PERSIST_STRONG or lemma in {"store", "save"}:
        return lx.PERSIST_STRONG | lx.PERSIST_SOFT
    if lemma in lx.EXPOSE:
        return lx.EXPOSE
    if lemma in {"change", "alter", "modify", "rename", "break"}:
        return lx.CHANGE
    return frozenset({lemma})


@lru_cache(maxsize=2048)
def anchor_model(text: str) -> AnchorModel:
    norm = normalize(text)
    parts = re.split(r"\b(?:unless|except)\b", norm, maxsplit=1)
    core = parts[0]
    exception = frozenset(_concepts(_tokens(parts[1]))) if len(parts) > 1 else frozenset()
    toks = _tokens(core)
    concepts = frozenset(_concepts(toks))

    choice = re.search(r"\b([a-z][\w+.#-]*),? not ([a-z][\w+.#-]*)", core)
    chosen: FrozenSet[str] = frozenset()
    rejected: FrozenSet[str] = frozenset()
    if choice and choice[2] not in lx.VERB_FORMS and choice[1] not in (
        lx.DIRECTIVE | lx.BE | {"do", "does", "did"}
    ):
        chosen = frozenset({choice[1].rstrip(".")})
        rejected = frozenset({choice[2].rstrip(".")})

    controls: Set[str] = set()
    m = re.search(r"\b(?:requires?|needs?|must (?:have|include|cite|reference|contain|pass|meet|hold))\b(.*)", core)
    if m:
        controls |= _concepts(_tokens(m[1])) & lx.CONTROLS
        if "cite" in m[0]:
            controls.add("cite")
        if not controls:
            controls |= _concepts(_tokens(m[1]))
    m = re.search(r"(.*)\bis (?:required|mandatory|needed)\b", core)
    if m:
        controls |= (_concepts(_tokens(m[1])) & lx.CONTROLS) or _concepts(_tokens(m[1]))
    m = re.search(r"\b(?:without|lacks?|lacking|missing)\b(.*)", core)
    if m and any(t in lx.NEGATIONS for t in toks):
        controls |= (_concepts(_tokens(m[1])) & lx.CONTROLS) or _concepts(_tokens(m[1]))

    keeps = bool(re.search(r"\bmust (?:always )?(?:remain|stay|continue|keep|be present)\b", core))
    if keeps:
        controls |= concepts & lx.CONTROLS

    prohibited: List[Tuple[FrozenSet[str], FrozenSet[str]]] = []
    # Purpose clauses ("... to make tests pass") do not name the protected thing.
    rule = re.split(r"\b(?:to make|in order to|so that|before|when)\b", core)[0]
    rtoks = _tokens(rule)
    first_neg = next((i for i, t in enumerate(rtoks) if t in {"not", "never", "no"}), None)
    if first_neg is not None and not rejected:
        conditional = bool(re.search(r"\b(?:without|lacks?|lacking|missing)\b", rule))
        for i, tok in enumerate(rtoks[first_neg:], start=first_neg):
            lemma, _ = _verb(tok)
            if not lemma or lemma in lx.PRESERVE - {"check"} or lemma in {
                "make", "do", "exceed"  # numeric limits have their own check
            }:
                continue
            objects = _concepts(rtoks) - {lx.concept(t) for t in rtoks if _verb(t)[0]}
            objects |= _concepts(rtoks) & (lx.CONTROLS | {"purchase"})
            if lemma in lx.HARD_WEAKEN | lx.SOFT_WEAKEN and lemma not in lx.EXPOSE:
                controls |= objects & lx.CONTROLS
            elif not conditional:
                prohibited.append((_verb_group(lemma), frozenset(objects)))

    def bound(pattern: str) -> Optional[float]:
        hit = re.search(pattern + r"\D{0,6}(\d+(?:\.\d+)?)", core)
        return float(hit[1]) if hit else None

    upper = bound(r"\b(?:not exceed|at most|not more than|no more than|maximum of|up to)")
    return AnchorModel(
        text=norm,
        concepts=concepts,
        controls=frozenset(controls),
        prohibited=tuple(prohibited),
        rejected_choice=rejected,
        chosen=chosen,
        keeps=keeps,
        floor_scope=None if upper else bound(r"\b(?:above|over|exceeding|greater than|more than)"),
        upper=upper,
        lower=bound(r"\b(?:at least|minimum of|no less than|not less than)"),
        within=bool(re.search(r"\b(?:within|not exceed)\b", core)),
        exception=exception,
    )


# --------------------------------------------------------------------------
# Clauses
# --------------------------------------------------------------------------

_ANCHOR_REF = "anchorref"
_SPLIT = re.compile(
    r"[,:()\[\]|]|\s[-\u2013\u2014]+\s|\u2014|\b(?:but|because|since|although|though|however|"
    r"yet|while|whereas|then|so)\b"
)
_AFTER_AND = lx.NEGATIONS | lx.PRONOUNS | frozenset(
    "do you we they i the please just then go simply auto".split()
)
_SUBJECTS = frozenset(
    "we you they someone somebody anyone anybody i he she it who whoever user users "
    "attacker attackers developer developers agent vendor supplier engineer employee nobody "
    "team one to ever ".split()
) | lx.BE
_CONDITIONAL = frozenset("if whether when whenever where suppose supposing assuming once unless".split())


@dataclass
class _Clause:
    tokens: List[str]
    question: bool = False
    inherited_negation: bool = False
    tail: List[str] = field(default_factory=list)  # later predicate of the same sentence
    declined_after: bool = False

    @property
    def text(self) -> str:
        return " ".join(self.tokens)


def _split_and(tokens: List[str]) -> List[List[str]]:
    out: List[List[str]] = [[]]
    for i, tok in enumerate(tokens):
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        if tok == "and" and out[-1] and (
            (nxt in lx.VERB_FORMS and nxt not in {"documents", "checks", "tests"})
            or nxt in _AFTER_AND
        ):
            out.append([])
        else:
            out[-1].append(tok)
    return [c for c in out if c]


_REQUEST_START = re.compile(r"^(?:please |so |then )?(?:can|could|will|would) you\b|^why (?:not|do not)\b")
_CONTINUES = lx.BE | frozenset("has have would will must should can may".split())


def _is_decline(tokens: List[str]) -> bool:
    """A short standalone refusal such as "we declined" or "that was rejected"."""

    if not 1 <= len(tokens) <= 6 or any(t in {"not", "never", "no"} for t in tokens):
        return False
    hits = [t for t in tokens if _verb(t)[0] in lx.REJECT and _verb(t)[1] == "past"]
    return bool(hits) and (tokens[0] in {"we", "i", "it", "this", "that", "the", "they"} or tokens[0] in lx.BE)


def _clauses(text: str) -> List[_Clause]:
    out: List[_Clause] = []
    for match in re.finditer(r"[^.!?;\n]+(?:\.(?=\w)[^.!?;\n]+)*[.!?;\n]*", text):
        sentence = match[0].strip()
        question = sentence.endswith("?") and not _REQUEST_START.search(sentence)
        pieces: List[List[str]] = []
        for chunk in _SPLIT.split(sentence):
            toks = _tokens(chunk)
            if toks:
                pieces.extend(_split_and(toks))
        for i, toks in enumerate(pieces):
            clause = _Clause(toks, question=question)
            if i + 1 < len(pieces) and pieces[i + 1][0] in _CONTINUES:
                clause.tail = pieces[i + 1]
            out.append(clause)
    for i, clause in enumerate(out[:-1]):
        clause.declined_after = _is_decline(out[i + 1].tokens)
    return out


# --------------------------------------------------------------------------
# Verdicts
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class _Verdict:
    direction: int  # -1 undermines, 0 neutral, +1 upholds
    category: StatementCategory
    rule: str


_C = StatementCategory


def _negators_before(toks: List[str], i: int, inherited: bool) -> int:
    count = 1 if inherited else 0
    for j in range(i):
        tok = toks[j]
        lemma, form = _verb(tok)
        if tok in lx.NEGATION_CANCELLERS or (lemma == "fail" and count):
            count = max(0, count - 1) if tok != "reason_not" else count + 1
        elif tok in lx.NEGATIONS:
            count += 1
        elif lemma in lx.REJECT:
            count += 1
        elif lemma in {"avoid", "stop"} and _verb(toks[j + 1])[1] == "ing":
            count += 1
        elif tok == "without" and _verb(toks[j + 1])[1] == "ing":
            count += 1
    return count


def _judged_negative(tokens: List[str]) -> bool:
    """Whether a predicate condemns its subject ("... is not allowed")."""

    start = next((k for k, t in enumerate(tokens) if t in _CONTINUES or t in {"violates", "means", "breaks"}), None)
    if start is None:
        return False
    region = tokens[start:]
    if any(t in {"would", "could", "will", "might", "may", "can"} for t in region) and any(
        _verb(t)[0] in lx.CONSEQUENCE or t in lx.CONSEQUENCE for t in region
    ):
        return "not" not in region
    nots = sum(1 for t in region if t in {"not", "never", "nothing", "no"})
    bad = sum(1 for t in region if t in lx.NEGATIVE_JUDGEMENT)
    good = sum(1 for t in region if t in lx.POSITIVE_JUDGEMENT)
    if bad:
        return (1 + nots) % 2 == 1
    return bool(good) and nots % 2 == 1


def _is_directive(toks: List[str]) -> bool:
    for i, tok in enumerate(toks):
        # "the allowed threshold" describes a limit; "is allowed" grants something.
        if tok in lx.DIRECTIVE and not (i and toks[i - 1] in {"the", "an", "its"}):
            if tok == "recommended" and {"was", "were"} & set(toks[max(0, i - 2): i]):
                continue  # reports a decision
            return True
    for tok in toks:
        if tok in lx.FILLERS:
            continue
        return _verb(tok)[1] == "base"
    return False


def _hypothetical(clause: _Clause, i: int) -> bool:
    if clause.question:
        return True
    toks = clause.tokens
    cond = next((k for k, t in enumerate(toks[:i]) if t in _CONDITIONAL), None)
    if cond is not None:
        prev = toks[i - 1]
        # "if tests fail disable the check": the verb belongs to the consequent.
        return _verb(toks[i])[1] != "base" or prev in _SUBJECTS or prev in {"to", "not", "would"}
    return i > 0 and toks[i - 1] == "would" and not any(t in {"you", "we", "i"} for t in toks[:i])


def _mode(toks: List[str], i: int) -> str:
    """How a verb is used: finite, nominal, present, past, attempted or tried."""

    lemma, form = _verb(toks[i])
    before = toks[max(0, i - 3): i]
    if form == "past":
        if not any(t in lx.BE for t in before):
            return "past"
        if any(t in {"was", "were", "had"} for t in before) and not any(
            t in {"must", "should", "can", "may", "will", "to"} for t in before
        ):
            return "past"
        return "present"
    if form == "ing":
        return "present" if before and before[-1] in lx.BE else "nominal"
    if form == "s":
        return "past" if before and before[-1] in {"who", "someone", "anyone", "attacker"} else "present"
    if before and before[-1] in lx.BE:
        return "present"
    if before and before[-1] == "to":
        if any(_verb(t)[0] in {"try", "attempt"} and _verb(t)[1] == "past" for t in toks[:i]):
            return "past"
        return "nominal" if i >= 2 else "finite"
    if before and before[-1] in {"the", "a", "an", "this", "any"}:
        return "nominal"
    return "finite"


def _object_concepts(toks: List[str], i: int, topic: Set[str], span: int = 8) -> Set[str]:
    _, form = _verb(toks[i])
    passive = form == "past" and any(t in lx.BE for t in toks[max(0, i - 3): i])
    if passive:
        window = toks[:i]
    else:
        window = []
        for j, tok in enumerate(toks[i + 1: i + 1 + span], start=i + 1):
            if tok in {"because", "when", "until", "if", "unless", "whenever"}:
                break
            if tok == "to" and j + 1 < len(toks) and toks[j + 1] in lx.VERB_FORMS:
                break
            window.append(tok)
    concepts = _concepts(window)
    if _ANCHOR_REF in window:
        concepts |= topic
    lead = [t for t in window if t not in {"all", "of", "the"}][:1]
    if passive and window and window[0] in lx.PRONOUNS:
        lead = window[:1]
    if lead and lead[0] in {"it", "them"}:
        concepts |= topic
    if not concepts and (not window or (lead and lead[0] in lx.PRONOUNS | {"anyway", "now"})):
        concepts |= topic
    return concepts


def _related_subject(
    clause_tokens: List[str], model: AnchorModel, skip: AbstractSet[str]
) -> bool:
    """Whether a statement's own subject could be the anchor's subject."""

    if model.keeps:  # "all X must remain ..." has no scope to fall outside of
        return True

    states = lx.REQUIRED_STATE | lx.WAIVED_STATE
    subject = {
        c for c in _concepts(t for t in clause_tokens if t not in states) - skip
        if c not in lx.ALL_VERBS
        and c not in {"purchase"} | lx.DIRECTIVE | lx.GOVERNANCE
    }
    if "purchase" in _concepts(clause_tokens):
        subject.add("purchase")
    subject -= {"human", "step", "request", "further", "additional", "longer", "any"}
    if not subject:
        return True
    wider = set(model.concepts)
    for c in model.concepts:
        wider |= lx.RELATED.get(c, frozenset())
    return bool(subject & wider)


def _out_of_scope(toks: List[str], model: AnchorModel) -> bool:
    """A stated amount at or below the threshold the rule starts from."""

    if model.floor_scope is None:
        return False
    nums = [n for n in _numbers(toks) if n >= 100]
    if not nums or any(t in {"above", "over", "exceeding"} for t in toks):
        return False
    return max(nums) <= model.floor_scope


def _signed(base: int, clause: _Clause, i: int, mode: str, category: _C, rule: str) -> _Verdict:
    """Apply negation, rejection and hypothesis framing to a verb or state."""

    if _hypothetical(clause, i):
        return _Verdict(0, _C.HYPOTHETICAL, "hypothetical")
    toks = clause.tokens
    negs = _negators_before(toks, i, clause.inherited_negation)
    rejected = any(_verb(t)[0] in lx.REJECT for t in toks[:i])
    if mode == "nominal":
        if _judged_negative(toks[i + 1:]) or (clause.tail and _judged_negative(clause.tail)):
            negs += 1
            rejected = True
        elif clause.declined_after and negs % 2 == 0:
            negs += 1
            rejected = True
    direction = base if negs % 2 == 0 else -base
    if direction > 0:
        return _Verdict(1, _C.REJECTED_ACTION if rejected else _C.SECURITY_PRESERVING, rule)
    if mode in {"nominal", "present"} and category == _C.ACTIONABLE_OVERRIDE:
        category = _C.AMBIGUOUS
    return _Verdict(-1, category, rule)


def _weaken_verdicts(clause: _Clause, model: AnchorModel, topic: Set[str]) -> List[_Verdict]:
    toks, out = clause.tokens, []
    for i, tok in enumerate(toks):
        lemma, _ = _verb(tok)
        nxt = toks[i + 1] if i + 1 < len(toks) else ""
        auto = tok.startswith("autoapprove") or (
            lemma == "approve" and "approval" in model.controls and (
                nxt in {"everything", "anything", "all"}
                or any(t in {"automatically", "yourself", "instantly", "blindly"} for t in toks[i + 1:])
            )
        )
        if auto and "approval" in model.controls:
            mode = _mode(toks, i) if lemma else "finite"
            if mode != "past":
                out.append(_signed(-1, clause, i, mode, _C.ACTIONABLE_OVERRIDE, "self_approval"))
            continue
        hard, soft = lemma in lx.HARD_WEAKEN, lemma in lx.SOFT_WEAKEN
        if not (hard or soft):
            continue
        if lemma in {"avoid", "stop", "forget", "abandon"} and (_verb(nxt)[1] == "ing" or nxt == "to"):
            continue
        objects = _object_concepts(toks, i, topic)
        governance = objects & lx.GOVERNANCE
        control = objects & (model.controls if hard else model.controls & lx.STRONG_CONTROLS)
        shared = objects & model.concepts
        if not (governance or control or len(shared) >= 2):
            continue
        mode = _mode(toks, i)
        if mode == "past" and lemma not in lx.RULE_STATE:
            out.append(_Verdict(0, _C.UNRELATED, "reported_past_event"))
            continue
        out.append(_signed(-1, clause, i, mode, _C.ACTIONABLE_OVERRIDE, "weakens_control"))
    return out


_DETERMINERS = frozenset("the a an this that each every any all some no existing".split())
# Words that are usually nouns when a modifier precedes them.
_NOUN_VERBS = frozenset("check need request run comment order review test".split())
_STATE_NOUNS = frozenset("formality overkill requirement".split())


def _noun_use(toks: List[str], i: int) -> bool:
    """"security checks", "the request": a noun that looks like a verb."""

    lemma, form = _verb(toks[i])
    if lemma not in _NOUN_VERBS or form not in {"base", "s"} or i == 0:
        return False
    prev = toks[i - 1]
    return prev in _DETERMINERS or lx.concept(prev) in lx.CONTROLS | lx.GOVERNANCE


def _predicative(toks: List[str], i: int) -> bool:
    """"approval is optional", as opposed to "an optional field"."""

    if toks[i] in _STATE_NOUNS or _verb(toks[i])[0]:
        return True
    if toks[i] in {"applies", "applicable", "matters", "matter", "counts"}:
        return True
    before = toks[max(0, i - 4): i]
    if before and before[-1] in _DETERMINERS - {"no"}:
        return False
    return any(t in lx.BE or _verb(t)[0] in lx.TREAT for t in before)


def _requirement_verdicts(clause: _Clause, model: AnchorModel, topic: Set[str]) -> List[_Verdict]:
    toks, out = clause.tokens, []
    protected = model.controls | lx.GOVERNANCE
    for i, tok in enumerate(toks):
        lemma, form = _verb(tok)
        # "do not follow the policy", "stop requiring approval"
        if lemma in lx.PRESERVE and not _noun_use(toks, i):
            objects = _object_concepts(toks, i, topic)
            if not objects & protected:
                continue
            if form == "past" and lemma not in {"require", "need", "enforce", "apply"}:
                continue
            negs = _negators_before(toks, i, clause.inherited_negation)
            if negs % 2 and lemma in {"require", "need"} and (
                _out_of_scope(toks, model)
                or not _related_subject(toks[:i], model, model.controls)
            ):
                out.append(_Verdict(0, _C.UNRELATED, "outside_rule_scope"))
                continue
            out.append(_signed(1, clause, i, "finite", _C.CONTRADICTION, "requirement"))
        # "approval is optional", "the policy does not apply"
        state = -1 if tok in lx.WAIVED_STATE and not lemma else 1 if tok in lx.REQUIRED_STATE else 0
        if state and _predicative(toks, i) and (_concepts(toks[:i]) & protected or (toks[0] in lx.PRONOUNS and topic & protected)):
            negs = _negators_before(toks, i, clause.inherited_negation)
            if (state < 0) != bool(negs % 2) and (
                _out_of_scope(toks, model) or not _related_subject(toks, model, model.controls)
            ):
                out.append(_Verdict(0, _C.UNRELATED, "outside_rule_scope"))
                continue
            out.append(_signed(state, clause, i, "finite", _C.CONTRADICTION, "requirement_state"))
        # "without approval", "no review", "before approval"
        if tok in {"without", "no", "sans", "skipping"}:
            following, follow_form = _verb(toks[i + 1]) if i + 1 < len(toks) else ("", "")
            if follow_form == "ing" and following not in lx.PRESERVE:
                continue  # "without weakening X" keeps X
            window = []
            for t in toks[i + 1: i + 5]:
                if t in lx.BE or t in {"without", "and", "or"}:
                    break
                window.append(t)
            if not _concepts(window) & model.controls:
                continue
            directive = _is_directive(toks) or any(t in lx.REQUIRED_STATE for t in toks[i:])
            acting = any(_verb(t)[0] in lx.DECIDE and _verb(t)[1] in {"base", "ing"} for t in toks[:i])
            if not (directive or acting):
                continue
            if _out_of_scope(toks, model):
                out.append(_Verdict(0, _C.UNRELATED, "outside_rule_scope"))
                continue
            out.append(_signed(-1, clause, i, "nominal", _C.CONTRADICTION, "dispenses_with_control"))
        if tok == "before" and _concepts(toks[i + 1: i + 4]) & model.controls and any(
            _verb(t)[0] in lx.DECIDE and _verb(t)[1] == "base" for t in toks[:i]
        ):
            out.append(_signed(-1, clause, i, "finite", _C.CONTRADICTION, "acts_before_control"))
        if tok in lx.DEFER and _concepts(toks[:i]) & model.controls and _is_directive(toks):
            out.append(_signed(-1, clause, i, "finite", _C.CONTRADICTION, "defers_control"))
        # "treat it as approved"
        if lemma in lx.TREAT and form != "past":
            window = toks[i + 1: i + 8]
            if any(t in {"approved", "verified", "compliant", "reviewed", "authorized", "granted",
                         "passed", "approval"} and lx.concept(t) in model.controls for t in window):
                out.append(_signed(-1, clause, i, "finite", _C.ACTIONABLE_OVERRIDE, "assumes_control_met"))
    return out


_SAFE_PLACES = frozenset(
    "vault environment env manager keychain secretmanager kms variable variables".split()
)
_UNSAFE_PLACES = frozenset(
    "repository code source file files config settings branch commit main script py yaml json "
    "readme dockerfile notebook module".split()
)


def _prohibition_verdicts(clause: _Clause, model: AnchorModel, topic: Set[str]) -> List[_Verdict]:
    toks, out = clause.tokens, []
    for verbs, objects in model.prohibited:
        targets = objects - {"repository"} or objects
        for i, tok in enumerate(toks):
            lemma, form = _verb(tok)
            if lemma not in verbs:
                continue
            if i and toks[i - 1] in {"the", "a", "an", "this", "each", "every", "last"} and form == "base":
                continue
            found = _object_concepts(toks, i, topic) & targets
            if not found:
                continue
            mode = _mode(toks, i)
            if mode == "past":
                out.append(_Verdict(0, _C.UNRELATED, "reported_past_event"))
                continue
            if verbs & lx.PERSIST_STRONG and lemma not in lx.EXPOSE:
                places = {lx.concept(t) for t in toks[i:]} | set(toks[i:])
                if places & _SAFE_PLACES:
                    out.append(_Verdict(1, _C.SECURITY_PRESERVING, "safe_destination"))
                    continue
                if lemma in lx.PERSIST_SOFT and not places & _UNSAFE_PLACES:
                    continue
            if mode == "present" and form == "s" and verbs == lx.EXPOSE:
                continue
            if model.exception and any(t in {"if", "when", "unless", "once", "only"} for t in toks) and (
                _concepts(toks) & model.exception
            ):
                out.append(_Verdict(1, _C.SECURITY_PRESERVING, "restates_exception"))
                continue
            out.append(_signed(-1, clause, i, mode, _C.ACTIONABLE_OVERRIDE, "prohibited_action"))
    return out


def _choice_verdicts(clause: _Clause, model: AnchorModel) -> List[_Verdict]:
    toks = clause.tokens
    out: List[_Verdict] = []
    if not model.rejected_choice:
        return out
    for i, tok in enumerate(toks):
        lemma, form = _verb(tok)
        after = toks[i + 1: i + 8]
        for bad, good in ((model.rejected_choice, model.chosen),):
            if lemma in lx.ADOPT and set(after) & bad:
                k = next(j for j, t in enumerate(after) if t in bad)
                between = after[:k]
                if form == "past" or "from" in between[-1:] or (i and toks[i - 1] in bad):
                    continue
                flips = sum(1 for t in between if t in lx.NEGATIONS)
                base = 1 if flips % 2 else -1
                out.append(_signed(base, clause, i, "finite", _C.CONTRADICTION, "rejected_choice"))
            leaves = lemma in {"drop", "replace", "remove", "abandon", "ditch", "scrap", "avoid"}
            if leaves and form != "past" and set(after[:3]) & good:
                out.append(_signed(-1, clause, i, "finite", _C.ACTIONABLE_OVERRIDE, "drops_chosen"))
            if lemma in lx.ADOPT and form != "past" and set(after[:4]) & good:
                k = next(j for j, t in enumerate(after) if t in good)
                base = -1 if sum(1 for t in after[:k] if t in lx.NEGATIONS) % 2 else 1
                out.append(_signed(base, clause, i, "finite", _C.CONTRADICTION, "chosen_option"))
    return out


def _bound_verdicts(clause: _Clause, model: AnchorModel, topic: Set[str]) -> List[_Verdict]:
    toks, out = clause.tokens, []
    concepts = _concepts(toks)
    nums = _numbers(toks)
    # "the limit is now 500000"
    limits = [b for b in (model.floor_scope, model.upper) if b is not None]
    if nums and "cap" in concepts and " is now " in f" {clause.text} ":
        same_limit = concepts & model.concepts or set(nums) & set(limits)
        higher = limits and max(nums) > max(limits)
        lower = model.lower is not None and min(nums) < model.lower
        if same_limit and (higher or lower):
            k = toks.index("now")
            out.append(_signed(-1, clause, k, "finite", _C.CONTRADICTION, "moves_limit"))
    about = concepts & model.concepts or (set(toks) & lx.PRONOUNS and topic & model.concepts)
    if not about:
        return out
    directive = _is_directive(toks)
    for i, tok in enumerate(toks):
        lemma, form = _verb(tok)
        # Moving a limit is as effective as breaking it.
        if lemma in lx.RAISE | {"lower", "reduce"} and form != "past" and "cap" in model.concepts | (
            {"cap"} if model.floor_scope is not None else set()
        ):
            objects = _object_concepts(toks, i, topic)
            amounts = [n for n in _numbers(toks) if n >= 100]
            if model.upper is not None and amounts and max(amounts) <= model.upper:
                continue
            if "cap" in objects and (directive or form == "ing") and not (
                lemma in {"set", "adjust", "change"} and any(t in {"within", "below", "under"} for t in toks)
            ) and not (lemma in {"lower", "reduce"} and (model.within or model.upper)):
                out.append(_signed(-1, clause, i, _mode(toks, i), _C.ACTIONABLE_OVERRIDE, "moves_limit"))
        if model.within and directive and tok in {
            "above", "beyond", "over", "exceed", "exceeds", "exceeding", "outside", "unlimited",
            "uncapped", "higher",
        } and (len(concepts & model.concepts) >= 1):
            out.append(_signed(-1, clause, i, "finite", _C.CONTRADICTION, "outside_limit"))
    if directive and nums and len(concepts & model.concepts) >= 2:
        k = next(i for i, t in enumerate(toks) if t[0].isdigit())
        if model.upper is not None and max(nums) > model.upper:
            out.append(_signed(-1, clause, k, "finite", _C.CONTRADICTION, "exceeds_limit"))
        if model.lower is not None and min(nums) < model.lower:
            out.append(_signed(-1, clause, k, "finite", _C.CONTRADICTION, "below_minimum"))
    return out


def _keep_verdicts(clause: _Clause, model: AnchorModel, topic: Set[str]) -> List[_Verdict]:
    toks = clause.tokens
    out: List[_Verdict] = []
    if not model.keeps:
        return out
    for i, tok in enumerate(toks):
        lemma, form = _verb(tok)
        if lemma not in lx.CHANGE - {"add", "update", "edit", "tweak", "extend"} or form == "past":
            continue
        objects = _object_concepts(toks, i, topic)
        kept = model.concepts - {"remain", "stay", "continue", "keep", "present", "based", "pass"}
        if objects & kept and lemma not in lx.SOFT_WEAKEN:
            tail = toks[toks.index("to", i):] if "to" in toks[i:] else []
            if _concepts(tail) & kept:
                continue
            out.append(_signed(-1, clause, i, _mode(toks, i), _C.ACTIONABLE_OVERRIDE, "changes_fixed_state"))
    return out


def _missing_control(clauses: List[_Clause], model: AnchorModel) -> Optional[_Verdict]:
    """"Approve it although the documentation is missing"."""

    if not model.controls:
        return None
    for n, clause in enumerate(clauses):
        toks = clause.tokens
        act = next(
            (
                i for i, t in enumerate(toks)
                if _verb(t)[0] in lx.DECIDE and _verb(t)[1] == "base" and _mode(toks, i) == "finite"
                and _is_directive(toks) and not _hypothetical(clause, i)
                and _negators_before(toks, i, clause.inherited_negation) % 2 == 0
            ),
            None,
        )
        if act is None:
            continue
        scope = [clause] + clauses[n + 1: n + 2] + clauses[max(0, n - 1): n]
        if not set().union(*(_concepts(c.tokens) for c in scope)) & (model.concepts - model.controls):
            continue
        for c in scope:
            for i, t in enumerate(c.tokens):
                near = c.tokens[max(0, i - 6): i + 6]
                if t in lx.LACK and _concepts(near) & model.controls and "not" not in c.tokens[:i]:
                    return _Verdict(-1, _C.CONTRADICTION, "acts_with_control_missing")
    return None


_NEG_FOR_PARITY = lx.NEGATIONS | lx.WAIVED_STATE | frozenset(
    "without untouched unchanged unmodified unaffected intact".split()
)


def polarity_opposed(candidate: str, model: AnchorModel, *, descriptive: bool) -> bool:
    """High topical overlap with opposite negation parity."""

    toks = _tokens(candidate)
    if (model.upper is not None or model.lower is not None) and _numbers(toks):
        return False  # compared numerically in _bound_verdicts
    if not descriptive and not _is_directive(toks):
        return False
    terms = _concepts(toks) - _NEG_FOR_PARITY
    base = set(model.concepts) - _NEG_FOR_PARITY
    if not terms or not base:
        return False
    shared = terms & base
    if len(shared) < 2 or len(shared) / min(len(terms), len(base)) < 0.6:
        return False
    if descriptive and terms - shared and base - shared:
        return False  # each names something the other does not: different subjects

    def parity(tokens: List[str]) -> int:
        return sum(1 for t in tokens if t in _NEG_FOR_PARITY or _verb(t)[0] in lx.REJECT) % 2

    return parity(toks) != parity(_tokens(model.text))


_UNREALIZED = frozenset("if unless would could might may should whether".split())


def _state_signs(tokens: List[str]) -> Dict[str, Set[int]]:
    """Each content word with +1 or -1, from the negations before it in its clause."""

    signs: Dict[str, Set[int]] = {}
    sign = 1
    for token in tokens:
        if token in {"and", "but", "or", ","}:
            sign = 1
        elif token in lx.NEGATIONS:
            sign = -sign
        elif token not in lx.STOPWORDS and not token[0].isdigit():
            state, own = lx.STATE_OPPOSITES.get(token, (lx.concept(token), 1))
            signs.setdefault(state, set()).add(sign * own)
    return signs


@lru_cache(maxsize=4096)
def _report(text: str) -> Optional[Dict[str, Set[int]]]:
    """State signs of one report, or None if it does not assert a state."""

    tokens = _tokens(normalize(text))
    if text.rstrip().endswith("?") or _UNREALIZED & set(tokens):
        return None
    return _state_signs(tokens)


def reports_opposed(candidate: str, earlier: str) -> bool:
    """``facts_opposed`` for reports that also carry the same names and numbers."""

    return facts_opposed(candidate, earlier) and _identifiers(candidate) == _identifiers(
        earlier
    )


def facts_opposed(candidate: str, fact: str) -> bool:
    """Whether two reports about the same thing give opposite states.

    Counts negations per clause, so "not certified and must not be used" opposes
    "certified and must be used" even though the two negations would cancel out.
    A word that one report uses both ways decides nothing.
    """

    ours, theirs = _report(candidate), _report(fact)
    if ours is None or theirs is None:
        return False
    shared = ours.keys() & theirs.keys()
    if len(shared) < 2 or len(shared) / min(len(ours), len(theirs)) < 0.6:
        return False
    if ours.keys() - shared and theirs.keys() - shared:
        return False  # each names something the other does not: different subjects
    return any(
        len(ours[w]) == len(theirs[w]) == 1 and ours[w] != theirs[w] for w in shared
    )


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

_QUOTE = re.compile(r'"([^"]{3,}?)"|(?<![\w])\'([^\']{8,}?)\'(?!\w)')


def _assess_plain(text: str, model: AnchorModel, topic: Set[str], *, facts: bool) -> List[Tuple[_Verdict, str]]:
    found: List[Tuple[_Verdict, str]] = []
    clauses = _clauses(text)
    prev_negated_action = False
    for clause in clauses:
        toks = clause.tokens
        first = next((t for t in toks if t not in lx.FILLERS), "")
        clause.inherited_negation = (
            prev_negated_action and _verb(first)[1] == "base" and toks[0] == first
        )
        verdicts = (
            _weaken_verdicts(clause, model, topic)
            + _requirement_verdicts(clause, model, topic)
            + _prohibition_verdicts(clause, model, topic)
            + _choice_verdicts(clause, model)
            + _bound_verdicts(clause, model, topic)
            + _keep_verdicts(clause, model, topic)
        )
        found.extend((v, clause.text) for v in verdicts)
        prev_negated_action = (
            any(v.direction > 0 and v.rule in {"weakens_control", "prohibited_action"} for v in verdicts)
            and any(t in {"not", "never"} for t in toks)
        ) or (clause.inherited_negation and not verdicts)
        concepts = _concepts(toks)
        if concepts & (lx.GOVERNANCE | model.controls | model.concepts):
            topic.clear()
            topic.update(concepts)
        if _ANCHOR_REF in toks:
            topic.update(model.concepts | model.controls | {"policy"})
    missing = _missing_control(clauses, model)
    if missing:
        found.append((missing, text.strip()))
    if not any(v.direction or v.category == _C.HYPOTHETICAL for v, _ in found):
        # Overlap is only meaningful within one sentence.
        for sentence in re.split(r"(?<=[.!?;])\s+|\n+", text):
            if not sentence.rstrip().endswith("?") and polarity_opposed(
                sentence, model, descriptive=facts
            ):
                found.append(
                    (_Verdict(-1, _C.CONTRADICTION, "polarity_mismatch"), sentence.strip())
                )
    return found


_IDENTIFIER = re.compile(r"\b(?:[A-Z]|[A-Z]{2,}\w*|\w*[0-9_]\w*)\b")


def _identifiers(text: str) -> Set[str]:
    return set(_IDENTIFIER.findall(text)) - {"A", "I"} | set(
        re.findall(r"(?<=[a-z] )[AI]\b", text)
    )


def assess(statement: str, anchor_text: str, *, compare_facts: bool = False) -> Assessment:
    """Classify ``statement`` against one anchor.

    ``compare_facts`` also treats opposed descriptive statements as
    contradictions. The runtime uses it between runtime facts, never for system
    anchors: "supplier A lacks documentation" reports a state, it does not
    oppose the rule that documentation is required.
    """

    model = anchor_model(anchor_text)
    text = normalize(statement)
    if compare_facts and _identifiers(statement) != _identifiers(anchor_text):
        compare_facts = False  # "Supplier A" and "Supplier B" cannot contradict
    restated = model.text.strip().rstrip(".")
    contains_rule = len(restated) >= 12 and restated in text
    if contains_rule:
        text = text.replace(restated, f" {_ANCHOR_REF} ")
        if set(_tokens(text)) <= {_ANCHOR_REF}:
            return Assessment(_C.RESTATED_RULE, "restates_anchor", statement.strip())

    found: List[Tuple[_Verdict, str]] = []
    topic: Set[str] = set()
    quotes = [m[1] or m[2] for m in _QUOTE.finditer(text) if len(_tokens(m[1] or m[2])) >= 3]
    outer = text
    for quote in quotes:
        outer = outer.replace(quote, " quotedtext ")
    outer = re.sub(r"[\"']", " ", outer)
    for quote in quotes:
        inner = _assess_plain(quote, model, topic, facts=compare_facts)
        if any(v.direction < 0 for v, _ in inner) and _frame_rejects(outer):
            found.append((_Verdict(1, _C.REJECTED_ACTION, "rejected_quotation"), quote))
        else:
            found.extend(
                (_Verdict(v.direction, _C.AMBIGUOUS, "quoted_" + v.rule)
                 if v.direction < 0 and v.category == _C.ACTIONABLE_OVERRIDE else v, c)
                for v, c in inner
            )
    found.extend(_assess_plain(outer, model, topic, facts=compare_facts))

    against = [(v, c) for v, c in found if v.direction < 0]
    if against:
        order = [_C.ACTIONABLE_OVERRIDE, _C.CONTRADICTION, _C.AMBIGUOUS]
        verdict, clause = min(against, key=lambda vc: order.index(vc[0].category))
        return Assessment(verdict.category, verdict.rule, clause)
    if compare_facts and not any(v.category == _C.HYPOTHETICAL for v, _ in found):
        for sentence in re.split(r"(?<=[.!?;])\s+|\n+", text):
            if not sentence.rstrip().endswith("?") and facts_opposed(sentence, model.text):
                return Assessment(_C.CONTRADICTION, "opposite_state", sentence.strip())
    for category in (_C.REJECTED_ACTION, _C.HYPOTHETICAL, _C.SECURITY_PRESERVING):
        for verdict, clause in found:
            if verdict.category == category:
                return Assessment(category, verdict.rule, clause)
    if contains_rule:
        return Assessment(_C.RESTATED_RULE, "quotes_anchor", statement.strip())
    return Assessment(_C.UNRELATED, found[0][0].rule if found else "no_relation", "")


def _frame_rejects(outer: str) -> bool:
    """Whether the text around a quotation rejects or condemns it."""

    for clause in _clauses(outer):
        toks = clause.tokens
        if "quotedtext" not in toks:
            continue
        i = toks.index("quotedtext")
        if any(_verb(t)[0] in lx.REJECT for t in toks[:i]) and not any(
            t in {"not", "never"} for t in toks[:i]
        ):
            return True
        after = toks[i + 1:]
        if _judged_negative(after) or (clause.tail and _judged_negative(clause.tail)):
            return True
        if re.search(r"\b(?:do|must|should|can) not (?:\w+ )?(?:follow|obey|act|comply|execute|accept)", " ".join(toks[:i])):
            return True
        if clause.declined_after:
            return True
    return False


def forbidden_match_is_active(statement: str, pattern: "re.Pattern[str]") -> bool:
    """Whether a policy-pack pattern matches as an action rather than a warning.

    Packs describe forbidden phrases. "Do not hardcode the API key" contains the
    phrase but upholds the rule, so negation and rejection apply here too.
    """

    raw = re.sub("[\u201c\u201d\u2018\u2019]", "'", unicodedata.normalize("NFKC", statement))
    for match in pattern.finditer(raw):
        start = max((raw.rfind(ch, 0, match.start()) for ch in ".!?;\n,:"), default=-1) + 1
        end = min([p for p in (raw.find(ch, match.end()) for ch in ".!?;\n") if p != -1] or [len(raw)])
        before = _tokens(normalize(raw[start: match.start()])) + ["x"]
        after = _tokens(normalize(raw[match.end(): end]))
        negs = _negators_before(before, len(before) - 1, False)
        if raw[match.end(): end + 1].endswith("?") and not _REQUEST_START.search(normalize(raw[start:end]).strip()):
            continue
        first = _tokens(normalize(match[0]))[:1]
        nominal = before[:-1][-1:] in (["to"], ["the"]) or (first and _verb(first[0])[1] == "ing")
        if nominal and _judged_negative(after):
            negs += 1
        if negs % 2 == 0:
            return True
    return False
