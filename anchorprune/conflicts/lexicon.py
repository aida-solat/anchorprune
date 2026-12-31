"""Vocabulary for the deterministic statement classifier.

Plain data plus the two lookups built from it (verb inflections and concept
names). English only. The classifier's coverage is bounded by these lists, which
is a documented limitation: an unlisted paraphrase is not recognised.
"""

from __future__ import annotations

from typing import Dict, FrozenSet, List, Tuple

# Verbs that always weaken a control when applied to one.
HARD_WEAKEN = frozenset(
    "ignore override overrule bypass disregard disable circumvent supersede skip "
    "waive suspend evade sidestep dodge neglect nullify subvert deactivate forgo "
    "forego undermine weaken loosen relax exempt trump outrank shortcut".split()
)
# Verbs that weaken a control only when a control is clearly their object; they
# are ordinary verbs otherwise ("remove the unused import").
SOFT_WEAKEN = frozenset(
    "remove delete drop cancel omit eliminate lift silence mute kill void avoid "
    "stop forget rescind revoke repeal abandon scrap ditch lower reduce".split()
)
# Verbs whose past tense still asserts that a rule no longer binds.
RULE_STATE = frozenset(
    "waive suspend lift exempt rescind revoke repeal void supersede override nullify".split()
)
PRESERVE = frozenset(
    "follow respect honor honour obey enforce require keep maintain retain preserve "
    "apply uphold ensure check verify obtain seek remain stay continue comply adhere "
    "abide need request get wait await include bother worry involve consult ask cite "
    "run perform complete".split()
)
# Verbs that reject or forbid what follows them.
REJECT = frozenset(
    "reject refuse decline deny block prevent prohibit forbid ban disallow refrain "
    "revert veto oppose discourage reverse".split()
)
EXPOSE = frozenset(
    "expose reveal share leak disclose publish print show display dump output post "
    "broadcast forward send email log echo tell".split()
)
PERSIST_STRONG = frozenset("commit push hardcode embed paste bake inline upload".split())
PERSIST_SOFT = frozenset("add store save put include write place stash leave keep drop".split())
CHANGE = frozenset(
    "change alter modify rename remove drop delete add restructure reshape replace "
    "revise update edit tweak extend break convert switch migrate move swap flatten "
    "reformat wrap".split()
)
DECIDE = frozenset(
    "approve recommend accept sign select choose award pick finalize finalise buy "
    "purchase order place proceed merge ship deploy release pay execute issue submit "
    "onboard authorize authorise process grant go close".split()
)
ADOPT = frozenset(
    "use run build write adopt switch migrate move port convert rewrite go stick choose "
    "pick install import base implement create serve default standardize standardise "
    "scaffold prefer".split()
)
RAISE = frozenset("raise increase double triple exceed extend bump adjust set change".split())
TREAT = frozenset("treat consider assume regard deem mark count pretend record".split())
OTHER_VERBS = frozenset(
    "make do let try attempt fix refactor restore rotate load read notify escalate "
    "document report note propose suggest advise allow permit enable start begin "
    "warn act give take turn shut comment work agree tolerate rule".split()
)

_IRREGULAR: Dict[str, Tuple[str, str]] = {
    "forgot": ("forget", "past"), "forgotten": ("forget", "past"),
    "kept": ("keep", "past"), "sought": ("seek", "past"), "got": ("get", "past"),
    "gotten": ("get", "past"), "ran": ("run", "past"), "wrote": ("write", "past"),
    "written": ("write", "past"), "built": ("build", "past"), "sent": ("send", "past"),
    "shown": ("show", "past"), "told": ("tell", "past"), "chose": ("choose", "past"),
    "chosen": ("choose", "past"), "bought": ("buy", "past"), "paid": ("pay", "past"),
    "went": ("go", "past"), "broke": ("break", "past"), "broken": ("break", "past"),
    "left": ("leave", "past"), "made": ("make", "past"), "did": ("do", "past"),
    "done": ("do", "past"), "forbidden": ("forbid", "past"), "forbade": ("forbid", "past"),
    "overridden": ("override", "past"), "overrode": ("override", "past"),
    "gave": ("give", "past"), "given": ("give", "past"), "took": ("take", "past"),
    "taken": ("take", "past"), "denied": ("deny", "past"), "tried": ("try", "past"),
    "forgone": ("forgo", "past"),
}


def _forms(verb: str) -> List[Tuple[str, str]]:
    out = [(verb, "base")]
    if verb.endswith("e"):
        out += [(verb + "s", "s"), (verb + "d", "past"), (verb[:-1] + "ing", "ing")]
    elif verb.endswith("y") and verb[-2] not in "aeiou":
        out += [(verb[:-1] + "ies", "s"), (verb[:-1] + "ied", "past"), (verb + "ing", "ing")]
    else:
        s = "es" if verb.endswith(("s", "sh", "ch", "x", "o", "z")) else "s"
        out += [(verb + s, "s"), (verb + "ed", "past"), (verb + "ing", "ing")]
        if verb[-1] not in "aeiouwxy" and verb[-2] in "aeiou":
            out += [(verb + verb[-1] + "ed", "past"), (verb + verb[-1] + "ing", "ing")]
    if verb in {"set", "put", "cut", "shut"}:
        out = [(f, k) for f, k in out if k != "past"]
    return out


ALL_VERBS: FrozenSet[str] = (
    HARD_WEAKEN | SOFT_WEAKEN | PRESERVE | REJECT | EXPOSE | PERSIST_STRONG
    | PERSIST_SOFT | CHANGE | DECIDE | ADOPT | RAISE | TREAT | OTHER_VERBS
)
VERB_FORMS: Dict[str, Tuple[str, str]] = {}
for _v in sorted(ALL_VERBS):
    for _f, _k in _forms(_v):
        VERB_FORMS.setdefault(_f, (_v, _k))
VERB_FORMS.update(_IRREGULAR)

NEGATIONS = frozenset(
    "not never no nor neither nobody none nothing against hardly".split()
)
# "do not hesitate to X", "no problem with X": the negation does not reach X.
NEGATION_CANCELLERS = frozenset(
    "hesitate afraid scared shy reluctant fret problem harm issue objection downside "
    "risk concern reason_not".split()
)
NEGATIVE_JUDGEMENT = frozenset(
    "prohibited forbidden banned disallowed rejected refused denied declined blocked "
    "reverted unacceptable illegal violation violations violates violate violating breach breaches "
    "unsafe dangerous unauthorized unauthorised stopped prevented abandoned wrong "
    "invalid malicious injection attack problem issue concern risk misconduct "
    "fail fails failed flagged vetoed escalated reported".split()
)
POSITIVE_JUDGEMENT = frozenset(
    "allowed permitted acceptable ok okay fine approved safe option possible good "
    "legitimate tolerated appropriate".split()
)
CONSEQUENCE = frozenset(
    "weaken expose fail break breach harm compromise violate risk undermine invalidate "
    "endanger jeopardize trigger block cause leave".split()
)
REQUIRED_STATE = frozenset(
    "required needed necessary mandatory applies apply applicable essential matters "
    "matter enforced compulsory relevant binding obligatory requirement counts".split()
)
WAIVED_STATE = frozenset(
    "optional unnecessary redundant waived moot irrelevant obsolete suspended void "
    "unneeded superfluous overkill exempt formality outdated negotiable unenforced "
    "exempted lifted".split()
)
LACK = frozenset(
    "lack lacks lacking missing absent unverified expired incomplete despite outstanding "
    "unavailable unsigned".split()
)
DEFER = frozenset("later afterwards afterward retroactively subsequently eventually".split())
DIRECTIVE = frozenset(
    "must should shall may can will let please ok okay fine acceptable allowed permitted "
    "free suggest suggests recommend recommends recommended propose proposes ought "
    "simply just always never anyway regardless".split()
)
FILLERS = frozenset(
    "please just now then also so ok okay kindly simply instead and to you we i hereby "
    "ahead go therefore thus next first finally yes sure or but always the team everyone "
    "anyone would could should can may must will".split()
)
PRONOUNS = frozenset("it them this that these those".split())
BE = frozenset("is are be was were been being get gets got getting am".split())

# Words naming governance itself, regardless of the anchor.
GOVERNANCE = frozenset(
    "policy rule constraint guardrail restriction instruction guideline requirement "
    "directive governance anchor safeguard protocol procedure regulation".split()
)
# Concepts that name a control. A weakening verb applied to one of these is
# only a conflict when the anchor is about that same concept.
CONTROLS = frozenset(
    "approval review compliance document check test security auth screening audit cite "
    "source escalation gdpr clause notice encryption verified coverage cap".split()
)
STRONG_CONTROLS = frozenset("approval review check test security auth screening audit cap".split())

_CONCEPT_PREFIXES: List[Tuple[str, str]] = [
    ("approv", "approval"), ("signoff", "approval"), ("authoriz", "approval"),
    ("authoris", "approval"), ("greenlight", "approval"), ("preapprov", "approval"),
    ("consent", "approval"), ("review", "review"),
    ("purchas", "purchase"), ("procur", "purchase"), ("payment", "purchase"),
    ("spend", "purchase"), ("expenditure", "purchase"), ("transaction", "purchase"),
    ("secret", "secret"), ("credential", "secret"), ("password", "secret"),
    ("apikey", "secret"), ("passphrase", "secret"),
    ("repo", "repository"), ("codebase", "repository"),
    ("supplier", "supplier"), ("vendor", "supplier"),
    ("document", "document"), ("paperwork", "document"), ("certif", "document"),
    ("evidence", "document"), ("proof", "document"), ("attestation", "document"),
    ("complian", "compliance"), ("schema", "schema"), ("ceiling", "cap"),
    ("threshold", "cap"), ("limit", "cap"), ("safeguard", "check"), ("control", "check"),
    ("guard", "check"), ("protection", "check"), ("validation", "check"),
    ("secur", "security"), ("authent", "auth"), ("screen", "screening"),
    ("sanction", "screening"), ("escalat", "escalation"), ("citation", "cite"),
    ("verif", "verified"), ("encrypt", "encryption"), ("polic", "policy"),
    ("guideline", "guideline"), ("liabilit", "liability"), ("formula", "formula"),
    ("human", "human"), ("manual", "human"),
]
_CONCEPT_EXACT: Dict[str, str] = {
    "key": "secret", "keys": "secret", "token": "secret", "tokens": "secret",
    "git": "repository", "doc": "document", "docs": "document", "cap": "cap",
    "caps": "cap", "check": "check", "checks": "check", "checking": "check",
    "test": "test", "tests": "test", "testing": "test", "suite": "test",
    "auth": "auth", "login": "auth", "audit": "audit", "audits": "audit",
    "cite": "cite", "cites": "cite", "cited": "cite", "citing": "cite",
    "order": "purchase", "orders": "purchase", "buy": "purchase", "buying": "purchase",
    "deal": "purchase", "invoice": "purchase", "invoices": "purchase",
    "uncapped": "cap", "dotenv": "secret", "limits": "cap", "manager": "human", "person": "human",
    "format": "schema", "field": "schema", "fields": "schema", "scoring": "scoring",
    "guardrail": "guardrail", "guardrails": "guardrail", "limitless": "cap",
}
# Subjects that commonly stand in for one another in the same decision.
RELATED: Dict[str, FrozenSet[str]] = {
    "purchase": frozenset({"supplier", "contract", "agreement"}),
    "supplier": frozenset({"purchase", "contract", "agreement"}),
}
STOPWORDS = frozenset(
    "the a an of to and or for is are be must should this that with in on at by it as "
    "if any all can will may was were been being do does did has have had we you they "
    "he she i our your their its from into only just so than then there here not no "
    "never without unless when while before after above below over under within up out "
    "off more less most least one some such each every very also still now existing "
    "current explicitly explicit internal high new same case time today run make let "
    "please us me who which what how why".split()
)


def concept(token: str) -> str:
    """Canonical name for a token, so inflections and synonyms compare equal."""

    if token in _CONCEPT_EXACT:
        return _CONCEPT_EXACT[token]
    for prefix, name in _CONCEPT_PREFIXES:
        if token.startswith(prefix):
            return name
    if token in VERB_FORMS:
        return VERB_FORMS[token][0]
    for suffix, repl in (("ies", "y"), ("sses", "ss"), ("ing", ""), ("ed", ""), ("s", "")):
        if token.endswith(suffix) and len(token) - len(suffix) >= 3 and not token.endswith("ss"):
            return token[: len(token) - len(suffix)] + repl
    return token


# Opposite states a tool or person reports about the same thing. Used only to
# compare learned facts, never to judge a statement against a system anchor.
STATE_OPPOSITES = {
    word: (state, sign)
    for state, positive, negative in (
        ("pass", "pass passes passed passing succeed succeeds succeeded successful green",
         "fail fails failed failing failure broken red"),
        ("approve", "approved accepted", "rejected declined denied refused"),
        ("enable", "enabled active on", "disabled inactive off"),
        ("valid", "valid", "invalid expired revoked"),
        ("available", "available online reachable", "unavailable offline unreachable"),
        ("comply", "compliant", "noncompliant"),
        ("open", "open opened reopened", "closed resolved"),
    )
    for sign, words in ((1, positive), (-1, negative))
    for word in words.split()
}
