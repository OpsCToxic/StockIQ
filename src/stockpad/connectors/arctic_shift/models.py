from datetime import datetime

from pydantic import BaseModel


class RedditPost(BaseModel):
    id: str  # Reddit's base-36 id
    subreddit: str
    author: str
    created_at: datetime
    title: str
    excerpt: str  # the first EXCERPT_CHARS of the post's text, never the whole body
    url: str  # https://www.reddit.com + permalink
    score: int | None = None
    num_comments: int | None = None
    upvote_ratio: float | None = None
    flair: str | None = None
    digest: str  # sha256 of the post as sent, for the document row
