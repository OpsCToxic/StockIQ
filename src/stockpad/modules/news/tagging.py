"""Moved to `stockpad.entities.tagging` (ADR 0024: Reddit posts use it too). Kept so news imports
read as before."""

from stockpad.entities.tagging import (
    CONF_AGREE,
    CONF_CAP,
    HEADLINE_RELEVANCE,
    QUEUE_SOURCE,
    SUMMARY_RELEVANCE,
    Resolver,
    Tag,
    route_to_review,
    store_tags,
    tag_article,
)

__all__ = [
    "CONF_AGREE",
    "CONF_CAP",
    "HEADLINE_RELEVANCE",
    "QUEUE_SOURCE",
    "SUMMARY_RELEVANCE",
    "Resolver",
    "Tag",
    "route_to_review",
    "store_tags",
    "tag_article",
]
