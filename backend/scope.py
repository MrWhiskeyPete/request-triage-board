"""The branch view can hide accounts that belong to another team.

Defaults are empty. Set TRIAGE_READONLY_EXCLUDE_PATTERNS (and optional
exclude domains in code or env) so the read-only board hides those accounts
in every list, count, and direct lookup. The admin board still loads the
full pipeline.
"""

from __future__ import annotations

DEFAULT_READONLY_EXCLUDE_PATTERNS: tuple[str, ...] = ()
DEFAULT_READONLY_EXCLUDE_DOMAINS: tuple[str, ...] = ()


def exclude_patterns(extra: tuple[str, ...] | list[str] | None = None) -> list[str]:
    """Start from the defaults, then add extra patterns from the environment."""
    patterns = list(DEFAULT_READONLY_EXCLUDE_PATTERNS)
    for item in extra or ():
        text = str(item or "").strip().casefold()
        if text and text not in patterns:
            patterns.append(text)
    return patterns


def is_excluded_from_readonly(job: dict, extra_patterns: tuple[str, ...] | list[str] | None = None) -> bool:
    """True when this job should be hidden from the branch / read-only view."""
    refs = job.get("refs") or []
    if isinstance(refs, str):
        ref_text = refs
    else:
        ref_text = " ".join(str(item) for item in refs)
    blob = " ".join(
        [
            str(job.get("customer") or ""),
            str(job.get("contact_email") or ""),
            str(job.get("ask") or ""),
            ref_text,
        ]
    ).casefold()
    if any(pattern and pattern in blob for pattern in exclude_patterns(extra_patterns)):
        return True
    email = str(job.get("contact_email") or "").casefold()
    return any(f"@{domain}" in email for domain in DEFAULT_READONLY_EXCLUDE_DOMAINS)
