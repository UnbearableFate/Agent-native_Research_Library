"""A0 experiments, not runtime enforcement. No services or real data required.

For the optional token workload use:
uv run --frozen --with tiktoken==0.12.0 python -m tests.scenarios.a0
"""

import json
from pathlib import Path

FIXTURE = json.loads(Path(__file__).with_suffix(".json").read_text())
FIELDS = {
    "split": {
        "input_tokens",
        "cache_creation_input_tokens",
        "cache_read_input_tokens",
        "output_tokens",
    },
    "inclusive": {"input_tokens", "output_tokens", "cached_tokens", "reasoning_tokens"},
    "disjoint": {"input_tokens", "output_tokens", "reasoning_tokens"},
}


def charge(layout, usage):
    """Strict fixture layouts, not vendor parsers. Unknown shapes must not refund."""
    if set(usage) != FIELDS.get(layout) or any(type(n) is not int or n < 0 for n in usage.values()):
        raise ValueError("unknown usage")
    if layout == "inclusive":
        if (
            usage["cached_tokens"] > usage["input_tokens"]
            or usage["reasoning_tokens"] > usage["output_tokens"]
        ):
            raise ValueError("inconsistent components")
        return usage["input_tokens"] + usage["output_tokens"]
    return sum(usage.values())


class FixtureGateway:
    """Serial, one envelope. The mock upstream contract counts UTF-8 bytes + 8 framing units."""

    def __init__(self, total):
        if type(total) is not int or total <= 0:
            raise ValueError("invalid limit")
        self.remaining = total
        self.forwarded = 0
        self.overshoot = 0
        self.stopped = False

    def invoke(self, body, generation_bound, upstream):
        if self.stopped or type(generation_bound) is not int or generation_bound <= 0:
            raise ValueError("unsupported")
        input_size = len(body.encode()) + 8
        reserved = input_size + generation_bound
        if reserved > self.remaining:
            raise ValueError("denied before dispatch")
        self.remaining -= reserved
        self.forwarded += 1
        self.stopped = True
        layout, usage = upstream(body, generation_bound)
        actual = charge(layout, usage)
        reported_input = usage["input_tokens"]
        if layout == "split":
            reported_input += (
                usage["cache_creation_input_tokens"] + usage["cache_read_input_tokens"]
            )
        excess = max(0, actual - reserved)
        self.overshoot = max(self.overshoot, excess)
        if reported_input > input_size or actual - reported_input > generation_bound:
            self.remaining -= excess
            raise ValueError("untrusted provider contract")
        self.remaining += reserved - actual
        self.stopped = False
        return actual


def mock_model(body, limit):
    return "disjoint", {
        "input_tokens": len(body.encode()) + 8,
        "output_tokens": limit // 2,
        "reasoning_tokens": limit - limit // 2,
    }


def walk(fetch, route):
    """One allowlisted provider, opaque cursors. A failed page never becomes an empty end."""
    cursor = None
    seen = set()
    while cursor not in seen:
        seen.add(cursor)
        page = fetch(route, cursor)
        yield from page["records"]
        cursor = page["next"]
        if cursor is None:
            return
    raise ValueError("cursor loop")


def fixture_fetch(route, cursor):
    pages = FIXTURE["routes"][route]
    index = 0 if cursor is None else int(cursor)
    return {"records": pages[index], "next": str(index + 1) if index + 1 < len(pages) else None}


def provider_replay():
    found = set()
    usable = set()
    result = {}
    for route in FIXTURE["routes"]:
        before = found.copy()
        for record in walk(fixture_fetch, route):
            work, state = FIXTURE["works"][record]
            if work is not None:
                found.add(work)
                if state == "valid":
                    usable.add(work)
        result[route] = sorted(found - before)
    return result, sorted(found), sorted(usable)


def windows(i, sections):
    methods, results = ["Methods"], ["Results"]
    for k in range(sections):
        methods.append(
            f"Trial {i}.{k}: compare A with B under matched conditions across {i + k} batches. Timing is unspecified."
        )
        results.append(
            f"Trial {i}.{k}: A wins at 4 steps but B wins at 8. At seed {i * k} the reported difference is {k / 10:.1f}."
        )
    return "\n".join(methods), "\n".join(results)


def workload(encode, sections, calls, *, compact=False):
    """Serialize the growing prompt again on every sample, no hidden provider overhead."""
    base = "Compare each original, checking methods, outcomes and limitations.\n"
    history = base
    notes = []
    spent = 0
    rows = []
    for i in range(1, 1 + max(profile[2] for profile in FIXTURE["profiles"].values())):
        prior = spent
        if compact:
            history = base + "".join(notes)
        for j in range(calls):
            pair = windows(i, sections)
            segments = pair if calls == 1 else pair[j : j + 1]
            note = (
                f"Trial {i}: matched comparison. Check reversal in results.\n"
                if j + 1 < calls
                else f"Trial {i}: matched conditions; outcome reverses with step count. Timing cannot be inferred.\n"
            )
            history += "\n".join(segments) + "\n"
            size = len(encode(history))
            spent += size + len(encode(note))
            history += note
            notes.append(note)
        rows.append({"n": i, "increment": spent - prior, "total": spent, "last_input": size})
    return rows


def calibrate():
    import tiktoken

    enc = tiktoken.get_encoding("o200k_base")
    for paragraphs in (12, 48):
        for calls in (1, 2):
            rows = workload(enc.encode_ordinary, paragraphs, calls)
            compact = workload(enc.encode_ordinary, paragraphs, calls, compact=True)
            print(f"paragraphs/section={paragraphs} calls/work={calls}")
            for profile, (r, f, d) in FIXTURE["profiles"].items():
                if d:
                    print(profile, r, f, rows[d - 1], "notes_only_prior", compact[d - 1]["total"])
                else:
                    print(profile, r, f, "no examinations")


if __name__ == "__main__":
    print("meter:", [charge(layout, usage) for layout, usage, _ in FIXTURE["usage"]])
    print("provider:", provider_replay())
    calibrate()
