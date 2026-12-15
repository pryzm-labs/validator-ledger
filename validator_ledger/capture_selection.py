"""Immutable capture pins and explicitly declared revisions for offline replay."""

from .capture import DIGEST


def pins(value):
    """Normalize legacy (name, digest) and repeated selections, independent of input order."""
    if not value:
        return ()
    if isinstance(value[0], str):
        value = (value,)
    by_name = {}
    for name, digest in value:
        if not isinstance(name, str) or not name or not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            raise ValueError("A capture selection requires its name and manifest SHA-256")
        if by_name.setdefault(name, digest) != digest:
            raise ValueError("One bundle name has different manifest digests. Give distinct captures distinct names.")
    return tuple(sorted(by_name.items()))


def active_sources(sources, replacements):
    """A correction supersedes only observations for which it has a value."""
    sources = set(sources)
    return {source for source in sources if not sources.intersection(replacements.get(source, ()))}


def effective_observations(observations, replacements):
    """Select terminal evidence for one covered field. Callers omit unavailable observations.

    A value can describe an evidenced absence. The source name identifies a capture,
    while the full reference distinguishes observations within that capture.
    """
    observations = list(observations)
    sources = active_sources((ref.split("/", 1)[0] for ref, _ in observations), replacements)
    return [(ref, value) for ref, value in observations if ref.split("/", 1)[0] in sources]


